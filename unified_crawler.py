from __future__ import annotations

"""
Iranian Courses Central — unified async crawler: multiple Iranian tutorial sites in parallel,
fault-isolated per source.

Writes under ``output/`` (override with ``OUTPUT_DIR``):
  - ``output/raw/<source>.json`` — provider-native payload (``meta`` + ``items``).
  - ``output/<source>.json`` — normalized course rows (same shape as MySQL upsert).
  - ``output/<source>.csv`` — same rows as CSV.
  - ``output/all.json`` / ``output/all.csv`` — merge of all selected sources for this run.

MySQL is optional: set ``MYSQL_HOST`` in ``.env`` for professional upserts + soft-delete.

Source selection: ``--sources a,b`` **or** ``CRAWL_SOURCES=all|a,b`` **or** ``CRAWL_DISABLE=a,b``.

Maktabkhooneh "import from file": set ``MAKTABKHOONEH_IMPORT_JSON`` to a JSON file you already
exported (skips live API pagination). Legacy alias: ``MAKTABKHOONEH_JSON_PATH``.
"""

import asyncio
import contextlib
import csv
import hashlib
import io
import json
import math
import os
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

import aiohttp


def _runtime_dir() -> Path:
    """Project root (directory containing this file)."""
    return Path(__file__).resolve().parent


_RUNTIME_DIR = _runtime_dir()


DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) UnifiedCrawler/1.0",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "fa,en-US;q=0.9,en;q=0.8",
}


def _strip_quotes(v: str) -> str:
    v = v.strip()
    if len(v) >= 2 and ((v[0] == v[-1] == '"') or (v[0] == v[-1] == "'")):
        return v[1:-1]
    return v


def load_dotenv(path: str = ".env") -> None:
    """
    Minimal .env loader (no external dependency).
    - Supports KEY=VALUE (optional quotes)
    - Ignores blank lines and lines starting with #
    - Does not override existing environment variables
    """
    p = Path(path)
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue

        # Accept both common .env format and PowerShell-style lines:
        #   MYSQL_HOST=127.0.0.1
        #   $env:MYSQL_HOST="127.0.0.1"
        #   set MYSQL_HOST=127.0.0.1
        if s.lower().startswith("$env:"):
            s = s[5:].strip()
        if s.lower().startswith("set "):
            s = s[4:].strip()

        k, v = s.split("=", 1)
        k = k.strip().rstrip(":")
        v = _strip_quotes(v)
        if not k:
            continue
        if os.environ.get(k) is None:
            os.environ[k] = v


load_dotenv(str(_RUNTIME_DIR / ".env"))


def _env_int(name: str, default: int) -> int:
    v = os.environ.get(name)
    if not v:
        return default
    try:
        return int(v)
    except ValueError:
        return default


HTTP_TIMEOUT = _env_int("HTTP_TIMEOUT", 45)
CONCURRENCY = _env_int("CONCURRENCY", 24)
SAVE_EVERY_PAGES = _env_int("SAVE_EVERY_PAGES", 8)

OUTPUT_DIR = Path(os.environ.get("OUTPUT_DIR", "output")).expanduser()
if not OUTPUT_DIR.is_absolute():
    OUTPUT_DIR = _RUNTIME_DIR / OUTPUT_DIR

SABZLEARN_API_BASE = (os.environ.get("SABZLEARN_API_BASE") or "https://api.sabzlearn.ir").rstrip(
    "/"
)


def _maktabkhooneh_import_json_path() -> str | None:
    """Optional path to a previously exported Maktabkhooneh JSON (skip live API)."""
    return (os.environ.get("MAKTABKHOONEH_IMPORT_JSON") or os.environ.get("MAKTABKHOONEH_JSON_PATH"))


MAKTABKHOONEH_START_URL = os.environ.get(
    "MAKTABKHOONEH_START_URL", "https://maktabkhooneh.org/api/v1/courses/?page_size=200"
)

MYSQL_HOST = os.environ.get("MYSQL_HOST")
MYSQL_PORT = _env_int("MYSQL_PORT", 3306)
MYSQL_USER = os.environ.get("MYSQL_USER") or "root"
MYSQL_PASSWORD = os.environ.get("MYSQL_PASSWORD") or ""
MYSQL_DATABASE = os.environ.get("MYSQL_DATABASE") or "course_hub"

ENABLE_DETAIL_FETCH = (os.environ.get("ENABLE_DETAIL_FETCH") or "1") not in ("0", "false", "False")
DETAIL_CONCURRENCY = _env_int("DETAIL_CONCURRENCY", 18)
DETAIL_CONCURRENCY_7LEARN = _env_int("DETAIL_CONCURRENCY_7LEARN", min(5, DETAIL_CONCURRENCY))
DETAIL_CONCURRENCY_QUERA = _env_int("DETAIL_CONCURRENCY_QUERA", min(4, DETAIL_CONCURRENCY))
# Small pause after each detail HTTP response (reduces burst / 429 risk on strict sites).
DETAIL_REQUEST_PAUSE_MS = _env_int("DETAIL_REQUEST_PAUSE_MS", 100)


SOURCE_STEM: dict[str, str] = {
    "faradars": "faradars",
    "git_ir": "git_ir",
    "hamamooz": "hamamooz",
    "sabzlearn": "sabzlearn",
    "maktabkhooneh": "maktabkhooneh",
    "7learn": "7learn",
    "quera": "quera",
}

CSV_EXPORT_FIELDS: list[str] = [
    "source",
    "external_id",
    "title",
    "description",
    "url",
    "image_url",
    "price_current",
    "price_original",
    "price_display",
    "currency",
    "is_free",
    "rating",
    "rating_count",
    "students_count",
    "duration_minutes",
    "duration_text",
    "lessons_count",
    "level",
    "language",
    "source_category",
    "search_blob",
    "content_hash",
    "fetched_at",
    "instructors_json",
    "organization_json",
    "tags_json",
    "raw_json",
]


@dataclass(frozen=True)
class SourceOutputs:
    raw_json: Path
    normalized_json: Path
    normalized_csv: Path


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def log(msg: str) -> None:
    ts = datetime.now().strftime("%H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


def _safe_dump_json(path: Path, obj: Any, *, pretty: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    if pretty:
        txt = json.dumps(obj, ensure_ascii=False, indent=2)
    else:
        txt = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    tmp.write_text(txt, encoding="utf-8")
    tmp.replace(path)


def _json_ready_row(r: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in r.items():
        if v is None:
            out[k] = None
        elif hasattr(v, "isoformat"):
            out[k] = v.isoformat(sep=" ", timespec="seconds")
        elif isinstance(v, (dict, list)):
            out[k] = v
        else:
            out[k] = v
    return out


def _csv_cell(v: Any) -> str:
    if v is None:
        return ""
    if hasattr(v, "isoformat"):
        return v.isoformat(sep=" ", timespec="seconds")
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False)
    return str(v)


def _write_courses_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(CSV_EXPORT_FIELDS)
    for r in rows:
        w.writerow([_csv_cell(r.get(k)) for k in CSV_EXPORT_FIELDS])
    text = "\ufeff" + buf.getvalue()
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _batch_to_rows(source: str, batch: list[dict], fetched_at: datetime) -> list[dict[str, Any]]:
    if source == "faradars":
        return _rows_from_faradars(batch, fetched_at)
    if source == "git_ir":
        return _rows_from_git_ir(batch, fetched_at)
    if source == "hamamooz":
        return _rows_from_hamamooz(batch, fetched_at)
    if source == "sabzlearn":
        return _rows_from_sabzlearn(batch, fetched_at)
    if source == "maktabkhooneh":
        return _rows_from_maktabkhooneh(batch, fetched_at)
    if source == "7learn":
        return _rows_from_7learn(batch, fetched_at)
    if source == "quera":
        return _rows_from_quera(batch, fetched_at)
    return []


def _hash_obj(obj: Any) -> str:
    s = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def _mysql_available() -> bool:
    return bool(MYSQL_HOST)


def _mysql_connect():
    import pymysql

    return pymysql.connect(
        host=MYSQL_HOST,
        port=MYSQL_PORT,
        user=MYSQL_USER,
        password=MYSQL_PASSWORD,
        database=MYSQL_DATABASE,
        charset="utf8mb4",
        autocommit=False,
        cursorclass=pymysql.cursors.DictCursor,
    )


def _mysql_upsert_courses(conn, rows: list[dict[str, Any]]):
    if not rows:
        return (0, 0)
    # Upsert only a common, stable subset across sources; leave the rest nullable.
    sql = """
      INSERT INTO courses
        (source, external_id, title, description, url, image_url,
         price_current, price_original, price_display, currency, is_free,
         rating, rating_count, students_count, duration_minutes, duration_text,
         lessons_count, level, language, instructors_json, organization_json, tags_json,
         source_category, search_blob, content_hash, raw_json, fetched_at, last_seen_at, is_deleted)
      VALUES
        (%s,%s,%s,%s,%s,%s,
         %s,%s,%s,%s,%s,
         %s,%s,%s,%s,%s,
         %s,%s,%s,%s,%s,%s,
         %s,%s,%s,%s,%s,%s,%s)
      ON DUPLICATE KEY UPDATE
        title=VALUES(title),
        description=VALUES(description),
        url=VALUES(url),
        image_url=VALUES(image_url),
        price_current=VALUES(price_current),
        price_original=VALUES(price_original),
        price_display=VALUES(price_display),
        currency=VALUES(currency),
        is_free=VALUES(is_free),
        rating=VALUES(rating),
        rating_count=VALUES(rating_count),
        students_count=VALUES(students_count),
        duration_minutes=VALUES(duration_minutes),
        duration_text=VALUES(duration_text),
        lessons_count=VALUES(lessons_count),
        level=VALUES(level),
        language=VALUES(language),
        instructors_json=VALUES(instructors_json),
        organization_json=VALUES(organization_json),
        tags_json=VALUES(tags_json),
        source_category=VALUES(source_category),
        search_blob=VALUES(search_blob),
        content_hash=VALUES(content_hash),
        raw_json=VALUES(raw_json),
        fetched_at=VALUES(fetched_at),
        last_seen_at=VALUES(last_seen_at),
        is_deleted=0
    """
    args = []
    for r in rows:
        args.append(
            (
                r["source"],
                r["external_id"],
                r["title"],
                r.get("description"),
                r["url"],
                r.get("image_url"),
                r.get("price_current"),
                r.get("price_original"),
                r.get("price_display"),
                r.get("currency"),
                1 if r.get("is_free") else 0,
                r.get("rating"),
                r.get("rating_count"),
                r.get("students_count"),
                r.get("duration_minutes"),
                r.get("duration_text"),
                r.get("lessons_count"),
                r.get("level"),
                r.get("language") or "fa",
                json.dumps(r.get("instructors_json"), ensure_ascii=False)
                if r.get("instructors_json") is not None
                else None,
                json.dumps(r.get("organization_json"), ensure_ascii=False)
                if r.get("organization_json") is not None
                else None,
                json.dumps(r.get("tags_json"), ensure_ascii=False)
                if r.get("tags_json") is not None
                else None,
                r.get("source_category"),
                r.get("search_blob"),
                r["content_hash"],
                json.dumps(r.get("raw_json"), ensure_ascii=False)
                if r.get("raw_json") is not None
                else None,
                r["fetched_at"],
                r["last_seen_at"],
                0,
            )
        )

    with conn.cursor() as cur:
        cur.executemany(sql, args)
        # MySQL doesn't reliably return inserted vs updated per-row here.
        return (len(rows), 0)


def _mysql_mark_deleted(conn, source: str, run_started_at_utc_naive: datetime):
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE courses SET is_deleted=1 WHERE source=%s AND (last_seen_at IS NULL OR last_seen_at < %s)",
            (source, run_started_at_utc_naive),
        )


def _naive_utc(dt: datetime) -> datetime:
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def _row_common(
    *, source: str, external_id: str, title: str, url: str, raw_json: dict[str, Any], fetched_at: datetime
) -> dict[str, Any]:
    desc = (raw_json.get("description") or raw_json.get("meta_description") or raw_json.get("introduction") or None)
    if isinstance(desc, str):
        desc = desc.strip() or None
    blob = " ".join([x for x in [title, desc or ""] if x]).strip()
    return {
        "source": source,
        "external_id": external_id,
        "title": title,
        "description": desc,
        "url": url,
        "search_blob": blob or None,
        "raw_json": raw_json,
        "content_hash": _hash_obj({"title": title, "url": url, "desc": desc, "raw": raw_json}),
        "fetched_at": _naive_utc(fetched_at),
        "last_seen_at": _naive_utc(fetched_at),
        "language": "fa",
    }


def _rows_from_faradars(items: list[dict], fetched_at: datetime) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for r in items:
        ext_id = str(r.get("id") or r.get("sku") or "")
        title = (r.get("title") or "").strip()
        url = (r.get("url") or "").strip() or f"https://faradars.org/courses/{r.get('slug','')}"
        if not ext_id or not title or not url:
            continue
        row = _row_common(
            source="faradars",
            external_id=ext_id,
            title=title,
            url=url,
            raw_json=r,
            fetched_at=fetched_at,
        )
        price = r.get("price")
        try:
            pf = float(price) if price is not None else None
        except (TypeError, ValueError):
            pf = None
        dur = r.get("duration") if isinstance(r.get("duration"), dict) else {}
        row.update(
            {
                "image_url": r.get("png_image") or r.get("svg_image"),
                "price_current": pf,
                "price_original": pf,
                "currency": "IRR" if pf is not None else None,
                "is_free": pf == 0 if pf is not None else False,
                "students_count": int(r["total_student"])
                if r.get("total_student") is not None
                else None,
                "duration_minutes": int(dur.get("in_minutes"))
                if dur.get("in_minutes") is not None
                else None,
                "instructors_json": r.get("instructors"),
            }
        )
        out.append(row)
    return out


def _rows_from_git_ir(items: list[dict], fetched_at: datetime) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for r in items:
        ext_id = str(r.get("id") or "")
        title = (r.get("title") or "").strip()
        path = (r.get("url") or "").strip()
        url = f"https://git.ir{path}" if path.startswith("/") else path
        if not ext_id or not title or not url:
            continue
        row = _row_common(
            source="git_ir",
            external_id=ext_id,
            title=title,
            url=url,
            raw_json=r,
            fetched_at=fetched_at,
        )
        thumb = r.get("thumbnail")
        if isinstance(thumb, str) and thumb.startswith("/"):
            thumb = f"https://git.ir{thumb}"
        try:
            rating = float(r["rating_average"]) if r.get("rating_average") is not None else None
        except (TypeError, ValueError):
            rating = None
        try:
            rating_count = int(r["rating_count"]) if r.get("rating_count") is not None else None
        except (TypeError, ValueError):
            rating_count = None
        lessons = None
        ls = str(r.get("lessons") or "").strip()
        if ls.isdigit():
            lessons = int(ls)
        row.update(
            {
                "description": (r.get("meta_description") or "").strip() or None,
                "image_url": thumb,
                "price_display": str(r.get("original_price"))
                if r.get("original_price")
                else None,
                "is_free": not bool(r.get("original_price")),
                "rating": rating,
                "rating_count": rating_count,
                "duration_text": (r.get("duration") or "").strip() or None,
                "lessons_count": lessons,
                "level": (r.get("level") or "").strip() or None,
            }
        )
        out.append(row)
    return out


def _rows_from_hamamooz(items: list[dict], fetched_at: datetime) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for r in items:
        ext_id = str(r.get("courseID") or r.get("courseId") or "")
        title = (r.get("name") or "").strip()
        cid = r.get("courseID") or r.get("courseId")
        url = f"https://www.hamamooz.com/courseinfo/{cid}" if cid else ""
        if not ext_id or not title or not url:
            continue
        row = _row_common(
            source="hamamooz",
            external_id=ext_id,
            title=title,
            url=url,
            raw_json=r,
            fetched_at=fetched_at,
        )
        try:
            pc = float(r["courseFee"]) if r.get("courseFee") is not None else None
        except (TypeError, ValueError):
            pc = None
        try:
            po = float(r["oldCourseFee"]) if r.get("oldCourseFee") is not None else None
        except (TypeError, ValueError):
            po = None
        try:
            rating = float(r["rating"]) if r.get("rating") is not None else None
        except (TypeError, ValueError):
            rating = None
        try:
            rating_count = int(float(r["ratingCount"])) if r.get("ratingCount") is not None else None
        except (TypeError, ValueError):
            rating_count = None
        duration_minutes = None
        if r.get("contentDuration") is not None:
            try:
                duration_minutes = int(float(str(r["contentDuration"]))) // 60 or None
            except (TypeError, ValueError):
                duration_minutes = None
        inst = [{"name": r.get("teacherName")}] if r.get("teacherName") else None
        row.update(
            {
                "description": (r.get("description") or "").strip() or None,
                "image_url": (r.get("imageURL") or "").strip() or None,
                "price_current": pc,
                "price_original": po or pc,
                "currency": "IRR" if (pc is not None or po is not None) else None,
                "is_free": pc == 0 if pc is not None else False,
                "rating": rating,
                "rating_count": rating_count,
                "duration_minutes": duration_minutes,
                "source_category": (r.get("groupName") or "").strip() or None,
                "instructors_json": inst,
            }
        )
        out.append(row)
    return out


def _rows_from_sabzlearn(items: list[dict], fetched_at: datetime) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for r in items:
        ext_id = str(r.get("id") or r.get("slug") or "")
        title = (r.get("title") or "").strip()
        slug = (r.get("slug") or "").strip()
        url = f"https://sabzlearn.ir/course/{slug}/" if slug else ""
        if not ext_id or not title or not url:
            continue
        row = _row_common(
            source="sabzlearn",
            external_id=ext_id,
            title=title,
            url=url,
            raw_json=r,
            fetched_at=fetched_at,
        )
        thumb = r.get("thumbnail") if isinstance(r.get("thumbnail"), dict) else {}
        teacher = r.get("teacher") if isinstance(r.get("teacher"), dict) else {}
        inst = (
            [{"name": teacher.get("name"), "slug": teacher.get("slug")}]
            if teacher.get("name")
            else None
        )
        try:
            op = float(r["original_price"]) if r.get("original_price") is not None else None
        except (TypeError, ValueError):
            op = None
        try:
            dp = float(r["discounted_price"]) if r.get("discounted_price") is not None else None
        except (TypeError, ValueError):
            dp = None
        try:
            rating = float(r["rating_score"]) if r.get("rating_score") is not None else None
        except (TypeError, ValueError):
            rating = None
        try:
            students = int(r["students_enrolled"]) if r.get("students_enrolled") is not None else None
        except (TypeError, ValueError):
            students = None
        row.update(
            {
                "description": (r.get("description") or "").strip() or None,
                "image_url": thumb.get("url"),
                "price_current": dp,
                "price_original": op,
                "currency": "IRR" if (op is not None or dp is not None) else None,
                "is_free": bool(r.get("is_free")),
                "rating": rating,
                "students_count": students,
                "instructors_json": inst,
                "tags_json": r.get("tags") if isinstance(r.get("tags"), list) else None,
            }
        )
        out.append(row)
    return out


def _rows_from_maktabkhooneh(items: list[dict], fetched_at: datetime) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for r in items:
        ext_id = str(r.get("id") or r.get("slug_id") or "")
        title = (r.get("title") or "").strip()
        slug = (r.get("slug") or "").strip()
        url = f"https://maktabkhooneh.org/course/{slug}/" if slug else ""
        if not ext_id or not title or not url:
            continue
        row = _row_common(
            source="maktabkhooneh",
            external_id=ext_id,
            title=title,
            url=url,
            raw_json=r,
            fetched_at=fetched_at,
        )
        prices = r.get("prices") if isinstance(r.get("prices"), dict) else {}
        try:
            pr = float(prices.get("real")) if prices.get("real") is not None else None
        except (TypeError, ValueError):
            pr = None
        try:
            pd_ = float(prices.get("discounted")) if prices.get("discounted") is not None else None
        except (TypeError, ValueError):
            pd_ = None
        specs = r.get("specifics") if isinstance(r.get("specifics"), dict) else {}
        try:
            rating = float(specs.get("avg_rating")) if specs.get("avg_rating") is not None else None
        except (TypeError, ValueError):
            rating = None
        try:
            rating_count = int(specs.get("content_rate_count")) if specs.get("content_rate_count") is not None else None
        except (TypeError, ValueError):
            rating_count = None
        try:
            students = int(r.get("no_of_students")) if r.get("no_of_students") is not None else None
        except (TypeError, ValueError):
            students = None
        dur_minutes = None
        if r.get("required_hours") is not None:
            try:
                dur_minutes = int(float(r["required_hours"]) * 60)
            except (TypeError, ValueError):
                dur_minutes = None
        org = r.get("organization") if isinstance(r.get("organization"), dict) else None
        row.update(
            {
                "image_url": (r.get("image_url") or "").strip() or None,
                "price_current": pd_,
                "price_original": pr,
                "currency": "IRR" if (pr is not None or pd_ is not None) else None,
                "is_free": pd_ == 0 if pd_ is not None else False,
                "rating": rating,
                "rating_count": rating_count,
                "students_count": students,
                "duration_minutes": dur_minutes,
                "lessons_count": int(r["units_count"]) if r.get("units_count") is not None else None,
                "instructors_json": r.get("teachers") if isinstance(r.get("teachers"), list) else None,
                "organization_json": org,
            }
        )
        out.append(row)
    return out


def _rows_from_quera(items: list[dict], fetched_at: datetime) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for r in items:
        ext_id = str(r.get("id") or r.get("external_id") or r.get("slug") or "")
        title = (r.get("title") or r.get("name") or "").strip()
        url = (r.get("url") or "").strip()
        if not ext_id or not title or not url:
            continue
        row = _row_common(
            source="quera",
            external_id=ext_id,
            title=title,
            url=url,
            raw_json=r,
            fetched_at=fetched_at,
        )
        row.update(
            {
                "image_url": r.get("image_url"),
                "price_current": r.get("price_current"),
                "price_original": r.get("price_original"),
                "currency": r.get("currency") or "IRR",
                "is_free": bool(r.get("is_free")) if r.get("is_free") is not None else False,
                "level": r.get("level"),
                "duration_text": r.get("duration_text"),
            }
        )
        out.append(row)
    return out


def _rows_from_7learn(items: list[dict], fetched_at: datetime) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for r in items:
        ext_id = str(r.get("slug") or r.get("id") or "")
        title = (r.get("title") or "").strip()
        url = (r.get("url") or "").strip()
        if not ext_id or not title or not url:
            continue
        row = _row_common(
            source="7learn",
            external_id=ext_id,
            title=title,
            url=url,
            raw_json=r,
            fetched_at=fetched_at,
        )
        row.update(
            {
                "image_url": r.get("image_url"),
                "price_display": r.get("price_display"),
                "price_current": r.get("price_current"),
                "price_original": r.get("price_original"),
                "currency": "IRR" if (r.get("price_current") is not None or r.get("price_original") is not None) else None,
                "is_free": bool(r.get("is_free")) if r.get("is_free") is not None else False,
                "lessons_count": r.get("lessons_count"),
                "instructors_json": r.get("instructors_json"),
            }
        )
        out.append(row)
    return out


def _extract_maktab_results(blob: Any) -> list[dict]:
    if isinstance(blob, dict):
        c = blob.get("courses")
        if isinstance(c, dict) and isinstance(c.get("results"), list):
            return [x for x in c["results"] if isinstance(x, dict)]
        if isinstance(c, list):
            return [x for x in c if isinstance(x, dict)]
    if isinstance(blob, list):
        return [x for x in blob if isinstance(x, dict)]
    return []


def _extract_maktab_next(blob: Any) -> str | None:
    if isinstance(blob, dict):
        c = blob.get("courses")
        if isinstance(c, dict):
            n = c.get("next")
            return str(n) if n else None
    return None


@dataclass
class SourceState:
    name: str
    status: str = "pending"  # pending|running|ok|failed
    started_at: float | None = None
    finished_at: float | None = None
    pages_done: int = 0
    pages_total: int | None = None
    items_done: int = 0
    items_total: int | None = None
    last_error: str | None = None
    output_file: str | None = None

    def elapsed_s(self) -> float:
        end = self.finished_at or time.perf_counter()
        if not self.started_at:
            return 0.0
        return max(0.0, end - self.started_at)


async def _get_json(
    session: aiohttp.ClientSession, url: str, *, params: dict | None = None
) -> Any:
    async with session.get(
        url, headers=DEFAULT_HEADERS, params=params, timeout=HTTP_TIMEOUT
    ) as resp:
        resp.raise_for_status()
        return await resp.json()


async def _post_json(session: aiohttp.ClientSession, url: str, payload: dict) -> Any:
    h = {**DEFAULT_HEADERS, "Content-Type": "application/json;charset=UTF-8"}
    async with session.post(url, headers=h, json=payload, timeout=HTTP_TIMEOUT) as resp:
        resp.raise_for_status()
        return await resp.json()


async def _retry(
    fn: Callable[[], Awaitable[Any]],
    *,
    tries: int = 4,
    base_delay: float = 0.9,
    what: str = "request",
) -> Any:
    last = None
    for attempt in range(1, tries + 1):
        try:
            return await fn()
        except Exception as e:
            last = e
            if attempt == tries:
                break
            delay = base_delay * (2 ** (attempt - 1))
            # Respect rate limiting when possible.
            try:
                if isinstance(e, aiohttp.ClientResponseError) and e.status == 429:
                    delay = max(delay, 6.0 * attempt)
            except Exception:
                pass
            emsg = f"{type(e).__name__}: {e!s}".strip()
            log(f"⚠️ {what} failed (attempt {attempt}/{tries}): {emsg} — retry in {delay:.1f}s")
            await asyncio.sleep(delay)
    raise last  # type: ignore[misc]


async def crawl_faradars(
    session: aiohttp.ClientSession,
    st: SourceState,
    *,
    fetched_at: datetime,
    emit: Callable[[list[dict]], Awaitable[None]] | None = None,
) -> list[dict]:
    base = "https://api.faradars.org/api/client/v2/explore/product/search"
    per_page = 1000

    async def first():
        return await _get_json(session, base, params={"sort": "most_viewed", "count": per_page, "page": 1})

    data1 = await _retry(first, what="faradars page 1")
    total_pages = int(data1.get("pagination", {}).get("total_pages") or 1)
    total_items = data1.get("pagination", {}).get("total_items")
    st.pages_total = total_pages
    st.items_total = int(total_items) if isinstance(total_items, int) else None

    first_batch = [x for x in (data1.get("products") or []) if isinstance(x, dict)]
    out = list(first_batch)
    st.pages_done = 1
    st.items_done = len(out)
    if emit and first_batch:
        await emit(first_batch)

    sem = asyncio.Semaphore(min(CONCURRENCY, 16))

    async def fetch_page(p: int) -> list[dict]:
        async with sem:
            async def do():
                d = await _get_json(
                    session, base, params={"sort": "most_viewed", "count": per_page, "page": p}
                )
                return [x for x in (d.get("products") or []) if isinstance(x, dict)]

            return await _retry(do, what=f"faradars page {p}")

    if total_pages > 1:
        tasks = [fetch_page(p) for p in range(2, total_pages + 1)]
        for coro in asyncio.as_completed(tasks):
            items = await coro
            out.extend(items)
            st.pages_done += 1
            st.items_done = len(out)
            if emit and items:
                await emit(items)

    return [x for x in out if isinstance(x, dict)]


async def crawl_git_ir(
    session: aiohttp.ClientSession,
    st: SourceState,
    *,
    fetched_at: datetime,
    emit: Callable[[list[dict]], Awaitable[None]] | None = None,
) -> list[dict]:
    base_site = "https://git.ir"
    endpoint = f"{base_site}/courses/"
    batch = 96

    # warm-up cookies (some setups need it)
    async def warm():
        async with session.get(base_site, headers=DEFAULT_HEADERS, timeout=HTTP_TIMEOUT) as resp:
            resp.raise_for_status()
            return True

    await _retry(warm, what="git_ir bootstrap")

    async def get_page(p: int) -> dict:
        return await _get_json(session, endpoint, params={"sort": "newest", "pg": batch, "page": p})

    data1 = await _retry(lambda: get_page(1), what="git_ir page 1")
    total_records = int(data1.get("total_records") or 0)
    total_pages = max(1, math.ceil(total_records / batch)) if total_records else 1
    st.items_total = total_records if total_records else None
    st.pages_total = total_pages

    first_batch = [x for x in (data1.get("data") or []) if isinstance(x, dict)]
    out = list(first_batch)
    st.pages_done = 1
    st.items_done = len(out)
    if emit and first_batch:
        await emit(first_batch)

    sem = asyncio.Semaphore(CONCURRENCY)

    async def fetch_page(p: int) -> list[dict]:
        async with sem:
            d = await _retry(lambda: get_page(p), what=f"git_ir page {p}")
            return [x for x in (d.get("data") or []) if isinstance(x, dict)]

    if total_pages > 1:
        tasks = [fetch_page(p) for p in range(2, total_pages + 1)]
        for coro in asyncio.as_completed(tasks):
            items = await coro
            out.extend(items)
            st.pages_done += 1
            st.items_done = len(out)
            if emit and items:
                await emit(items)

    return [x for x in out if isinstance(x, dict)]


async def crawl_hamamooz(
    session: aiohttp.ClientSession,
    st: SourceState,
    *,
    fetched_at: datetime,
    emit: Callable[[list[dict]], Awaitable[None]] | None = None,
) -> list[dict]:
    url = "https://www.hamamooz.com/server/api/courses/CustomSearch"
    take = 96

    def payload(skip: int) -> dict:
        return {
            "GroupId": 0,
            "Skip": str(skip),
            "Take": str(take),
            "IsSpecial": False,
            "IsAudio": False,
            "PriceMinRange": None,
            "PriceMaxRange": None,
            "RateMinRange": None,
            "RateMaxRange": None,
            "Order": 0,
            "DurationFilters": [],
        }

    data1 = await _retry(lambda: _post_json(session, url, payload(0)), what="hamamooz page 1")
    total = int(data1.get("totalCount") or 0)
    pages = max(1, math.ceil(total / take)) if total else 1
    st.items_total = total if total else None
    st.pages_total = pages

    first_batch = [x for x in (data1.get("courses") or []) if isinstance(x, dict)]
    out = list(first_batch)
    st.pages_done = 1
    st.items_done = len(out)
    if emit and first_batch:
        await emit(first_batch)

    sem = asyncio.Semaphore(min(CONCURRENCY, 12))  # POST: be gentler

    async def fetch_skip(skip: int) -> list[dict]:
        async with sem:
            d = await _retry(lambda: _post_json(session, url, payload(skip)), what=f"hamamooz skip={skip}")
            return [x for x in (d.get("courses") or []) if isinstance(x, dict)]

    if pages > 1:
        tasks = [fetch_skip(i * take) for i in range(1, pages)]
        for coro in asyncio.as_completed(tasks):
            items = await coro
            out.extend(items)
            st.pages_done += 1
            st.items_done = len(out)
            if emit and items:
                await emit(items)

    return [x for x in out if isinstance(x, dict)]


async def crawl_sabzlearn(
    session: aiohttp.ClientSession,
    st: SourceState,
    *,
    fetched_at: datetime,
    emit: Callable[[list[dict]], Awaitable[None]] | None = None,
) -> list[dict]:
    out: list[dict] = []
    per = 100
    page = 1

    # First page determines last_page in meta
    async def get_page(p: int) -> dict:
        return await _get_json(
            session,
            f"{SABZLEARN_API_BASE}/api/v1/courses",
            params={"per_page": per, "page": p},
        )

    d1 = await _retry(lambda: get_page(1), what="sabzlearn page 1")
    payload = d1.get("data") or {}
    items = payload.get("items") or []
    meta = payload.get("meta") or {}
    last_page = int(meta.get("last_page") or 1)
    total = meta.get("total")
    st.pages_total = last_page
    st.items_total = int(total) if isinstance(total, int) else None

    first_batch = [x for x in items if isinstance(x, dict)]
    out.extend(first_batch)
    st.pages_done = 1
    st.items_done = len(out)
    if emit and first_batch:
        await emit(first_batch)

    for p in range(2, last_page + 1):
        dp = await _retry(lambda p=p: get_page(p), what=f"sabzlearn page {p}")
        pl = dp.get("data") or {}
        it = pl.get("items") or []
        batch = [x for x in it if isinstance(x, dict)]
        out.extend(batch)
        st.pages_done = p
        st.items_done = len(out)
        if emit and batch:
            await emit(batch)

    return out


async def crawl_maktabkhooneh(
    session: aiohttp.ClientSession,
    st: SourceState,
    *,
    fetched_at: datetime,
    emit: Callable[[list[dict]], Awaitable[None]] | None = None,
) -> list[dict]:
    # Import from a file you already saved (no live API calls) — see MAKTABKHOONEH_IMPORT_JSON.
    imp = _maktabkhooneh_import_json_path()
    if imp:
        p = Path(imp)
        raw = json.loads(p.read_text(encoding="utf-8"))
        items = _extract_maktab_results(raw)
        st.pages_total = 1
        st.pages_done = 1
        st.items_total = len(items)
        st.items_done = len(items)
        if emit and items:
            await emit(items)
        return items

    # Live API: follow "courses.next" pagination when available
    url: str | None = MAKTABKHOONEH_START_URL
    out: list[dict] = []
    page = 0
    while url:
        page += 1
        blob = await _retry(lambda url=url: _get_json(session, url), what=f"maktabkhooneh page {page}")
        batch = _extract_maktab_results(blob)
        out.extend(batch)
        st.pages_done = page
        st.items_done = len(out)
        if emit and batch:
            await emit(batch)
        url = _extract_maktab_next(blob)
        # total unknown until finished
    st.pages_total = st.pages_done
    st.items_total = len(out)
    return out


def _abs(base: str, href: str) -> str:
    if href.startswith("http://") or href.startswith("https://"):
        return href
    if not href.startswith("/"):
        href = "/" + href
    return base.rstrip("/") + href


_RE_7LEARN_CARD = re.compile(
    r'<a[^>]+href="(?P<href>https://7learn\.com/course/[^"]+)"[^>]*>[\s\S]*?'
    r'<img[^>]+src="(?P<img>[^"]+)"[^>]*>[\s\S]*?'
    r'<span class="title">(?P<title>[^<]+)</span>[\s\S]*?'
    r'مدرس:\s*(?P<teacher>[^<]+)<[\s\S]*?'
    r'(?P<sessions>[\d۰-۹]+)\s*<span>جلسه</span>',
    re.MULTILINE,
)


def _fa_digits_to_int(s: str) -> int | None:
    if not s:
        return None
    trans = str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789")
    t = s.translate(trans)
    t = re.sub(r"[^\d]+", "", t)
    return int(t) if t.isdigit() else None


def _parse_toman_price(text: str) -> int | None:
    # ex: "۲۰۰ هزار تومان" or "۹۵۹٬۰۰۰ تومان"
    if not text:
        return None
    trans = str.maketrans("۰۱۲۳۴۵۶۷۸۹٬،", "0123456789,,")
    t = text.translate(trans)
    # normalize separators
    t = t.replace(",", "")
    digits = re.findall(r"\d+", t)
    if not digits:
        return None
    n = int("".join(digits))
    if "هزار" in text:
        n *= 1000
    if "میلیون" in text:
        n *= 1_000_000
    # store in IRR (approx): many sites show تومان; keep as numeric and mark currency IRR for now
    # (If you want strict conversion, add *10 here.)
    return n


async def crawl_7learn(
    session: aiohttp.ClientSession,
    st: SourceState,
    *,
    fetched_at: datetime,
    emit: Callable[[list[dict]], Awaitable[None]] | None = None,
) -> list[dict]:
    base = "https://7learn.com"
    list_url = f"{base}/courses"

    async def get_list_html() -> str:
        async with session.get(list_url, headers=DEFAULT_HEADERS, timeout=HTTP_TIMEOUT) as resp:
            resp.raise_for_status()
            return await resp.text()

    html = await _retry(get_list_html, what="7learn list page")

    # only #online_course section is needed; cheap slicing
    idx = html.find('id="online_course"')
    if idx != -1:
        html2 = html[idx : idx + 400_000]  # enough window
    else:
        html2 = html

    items: list[dict] = []
    for m in _RE_7LEARN_CARD.finditer(html2):
        href = m.group("href")
        slug = href.rstrip("/").split("/")[-1]
        items.append(
            {
                "slug": slug,
                "url": href,
                "title": (m.group("title") or "").strip(),
                "image_url": (m.group("img") or "").strip(),
                "instructors_json": [{"name": (m.group("teacher") or "").strip()}],
                "lessons_count": _fa_digits_to_int(m.group("sessions") or ""),
            }
        )

    st.pages_total = 1
    st.pages_done = 1
    st.items_total = len(items)
    st.items_done = len(items)

    if emit and items:
        await emit(items)

    if not ENABLE_DETAIL_FETCH or not items:
        return items

    # Detail enrichment (description + prices) – fault tolerant per course
    sem = asyncio.Semaphore(DETAIL_CONCURRENCY_7LEARN)
    pause_s = DETAIL_REQUEST_PAUSE_MS / 1000.0

    async def enrich(it: dict) -> dict:
        async with sem:
            url = it["url"]

            async def get_html():
                async with session.get(url, headers=DEFAULT_HEADERS, timeout=HTTP_TIMEOUT) as resp:
                    resp.raise_for_status()
                    return await resp.text()

            try:
                h = await _retry(get_html, what=f"7learn detail {it.get('slug')}")
            except Exception:
                return it

            if pause_s > 0:
                await asyncio.sleep(pause_s)

            # description: .truncate-text (simple regex)
            md = re.search(r'class="truncate-text"[^>]*>(?P<t>[\s\S]*?)</', h)
            if md:
                desc = re.sub(r"<[^>]+>", " ", md.group("t"))
                it["description"] = re.sub(r"\s+", " ", desc).strip() or None

            # price block: has two spans; grab first struck-through + last bold
            # We keep original string in price_display too.
            p_old = re.search(r"before:bg-white[\s\S]*?>(?P<o>[^<]+تومان[^<]*)<", h)
            p_new = re.search(r'text-2xl[^>]*>(?P<n>[^<]+تومان[^<]*)<', h)
            if p_new:
                it["price_display"] = (p_new.group("n") or "").strip()
                it["price_current"] = _parse_toman_price(it["price_display"])
            if p_old:
                it["price_original"] = _parse_toman_price((p_old.group("o") or "").strip())
            return it

    tasks = [enrich(it) for it in items]
    enriched: list[dict] = []
    for coro in asyncio.as_completed(tasks):
        enriched.append(await coro)

    # emit full enriched set once more for DB updates (still cheap)
    if emit and enriched:
        await emit(enriched)
    return enriched


async def crawl_quera(
    session: aiohttp.ClientSession,
    st: SourceState,
    *,
    fetched_at: datetime,
    emit: Callable[[list[dict]], Awaitable[None]] | None = None,
) -> list[dict]:
    base = "https://quera.org"
    list_url = f"{base}/college"

    async def get_list_html() -> str:
        async with session.get(list_url, headers=DEFAULT_HEADERS, timeout=HTTP_TIMEOUT) as resp:
            resp.raise_for_status()
            return await resp.text()

    html = await _retry(get_list_html, what="quera list page")

    # Extract cards by linkbox hrefs: /college/landpage/<id>/<slug>
    hrefs = set(re.findall(r'href="(/college/landpage/\d+/[^"]+)"', html))
    items: list[dict] = []
    for h in hrefs:
        parts = h.strip("/").split("/")
        # ["college","landpage","12547","fundamentals-of-python"]
        ext_id = parts[2] if len(parts) >= 4 else h
        items.append({"id": ext_id, "url": _abs(base, h), "slug": parts[-1] if parts else None})

    st.pages_total = 1
    st.pages_done = 1
    st.items_total = len(items)
    st.items_done = len(items)

    # Enrich details by parsing JSON-LD (fast, stable)
    if items and ENABLE_DETAIL_FETCH:
        sem = asyncio.Semaphore(DETAIL_CONCURRENCY_QUERA)
        pause_s = DETAIL_REQUEST_PAUSE_MS / 1000.0

        async def enrich(it: dict) -> dict:
            async with sem:
                url = it["url"]

                async def get_html():
                    async with session.get(url, headers=DEFAULT_HEADERS, timeout=HTTP_TIMEOUT) as resp:
                        resp.raise_for_status()
                        return await resp.text()

                try:
                    h = await _retry(get_html, what=f"quera detail {it.get('id')}")
                except Exception:
                    return it

                if pause_s > 0:
                    await asyncio.sleep(pause_s)

                # Find JSON-LD Course
                for m in re.finditer(r'<script type="application/ld\+json">([\s\S]*?)</script>', h):
                    txt = m.group(1).strip()
                    if not txt:
                        continue
                    try:
                        obj = json.loads(txt)
                    except Exception:
                        continue
                    if isinstance(obj, dict) and obj.get("@type") == "Course":
                        it["title"] = obj.get("name") or it.get("title")
                        it["description"] = obj.get("description")
                        offers = obj.get("offers") if isinstance(obj.get("offers"), dict) else {}
                        price = offers.get("price")
                        cur = offers.get("priceCurrency")
                        try:
                            it["price_current"] = float(price) if price is not None else None
                        except (TypeError, ValueError):
                            it["price_current"] = None
                        it["currency"] = cur or "IRR"
                        # og:image is in meta; quick parse
                        im = re.search(r'property="og:image"\s+content="([^"]+)"', h)
                        if im:
                            it["image_url"] = im.group(1)
                        break

                # level is often in visible text; best-effort parse
                lv = re.search(r'<p class="chakra-text[^"]*">\s*(مقدماتی|متوسط|پیشرفته)\s*</p>', h)
                if lv:
                    it["level"] = lv.group(1)
                return it

        tasks = [enrich(it) for it in items]
        enriched: list[dict] = []
        for coro in asyncio.as_completed(tasks):
            enriched.append(await coro)
        items = enriched

    if emit and items:
        await emit(items)
    return items


CRAWLERS: dict[
    str,
    Callable[
        [aiohttp.ClientSession, SourceState],
        Awaitable[list[dict]],
    ],
] = {
    "faradars": crawl_faradars,
    "git_ir": crawl_git_ir,
    "hamamooz": crawl_hamamooz,
    "sabzlearn": crawl_sabzlearn,
    "maktabkhooneh": crawl_maktabkhooneh,
    "7learn": crawl_7learn,
    "quera": crawl_quera,
}


def _resolve_selected_sources(cli: list[str] | None) -> list[str]:
    """CLI ``--sources`` wins; else ``CRAWL_SOURCES`` / ``CRAWL_DISABLE``."""
    all_keys = list(CRAWLERS.keys())
    if cli is not None:
        for s in cli:
            if s not in CRAWLERS:
                raise SystemExit(f"Unknown source {s!r}. Choose from: {all_keys}")
        return cli

    raw = (os.environ.get("CRAWL_SOURCES") or "").strip()
    if raw:
        if raw.lower() == "all":
            return list(all_keys)
        picked = [x.strip() for x in raw.split(",") if x.strip()]
        bad = [x for x in picked if x not in CRAWLERS]
        if bad:
            raise SystemExit(f"Unknown source(s) in CRAWL_SOURCES: {bad}. Valid: {all_keys}")
        return picked

    dis = {x.strip() for x in (os.environ.get("CRAWL_DISABLE") or "").split(",") if x.strip()}
    for d in dis:
        if d not in CRAWLERS:
            raise SystemExit(f"Unknown source in CRAWL_DISABLE: {d!r}. Valid: {all_keys}")
    return [k for k in all_keys if k not in dis]


async def _reporter(states: dict[str, SourceState], *, interval_s: float = 2.0):
    # Render a single live-updating table (no scrolling spam).
    # Works in modern Windows terminals that support ANSI.
    last_key: tuple | None = None
    while True:
        await asyncio.sleep(interval_s)
        key_parts = []
        lines = []
        for name, st in states.items():
            key_parts.append(
                (
                    name,
                    st.status,
                    st.pages_done,
                    st.pages_total,
                    st.items_done,
                    st.items_total,
                )
            )
            pg = (
                f"{st.pages_done}/{st.pages_total}"
                if st.pages_total is not None
                else f"{st.pages_done}/?"
            )
            it = (
                f"{st.items_done}/{st.items_total}"
                if st.items_total is not None
                else f"{st.items_done}/?"
            )
            lines.append(
                f"- {name:12} {st.status:7} pages {pg:>9} items {it:>16}"
            )
        key = tuple(key_parts)
        if key != last_key:
            last_key = key
            # Clear screen and re-draw to keep it as ONE table.
            sys.stdout.write("\x1b[2J\x1b[H")
            sys.stdout.write(
                f"Unified Crawler  |  {datetime.now().strftime('%H:%M:%S')}\n\n"
                + "\n".join(lines)
                + "\n"
            )
            sys.stdout.flush()


async def _run_one_source(
    session: aiohttp.ClientSession,
    name: str,
    crawler,
    st: SourceState,
    paths: SourceOutputs,
):
    st.status = "running"
    st.started_at = time.perf_counter()
    st.output_file = str(paths.normalized_json)

    out: list[dict] = []
    fetched_at = datetime.now(timezone.utc)
    mysql_conn = None
    run_started_utc_naive = _naive_utc(fetched_at)

    async def emit(batch: list[dict]):
        nonlocal mysql_conn
        if not _mysql_available():
            return
        # Map first — only open MySQL after we know there is something to upsert.
        # Otherwise the first empty batch would open a connection and finally{} would still
        # run soft-delete for this source, wiping all rows even though nothing was written.
        rows = _batch_to_rows(name, batch, fetched_at)
        if not rows:
            return
        if mysql_conn is None:
            mysql_conn = _mysql_connect()
        await asyncio.to_thread(_mysql_upsert_courses, mysql_conn, rows)
        mysql_conn.commit()

    try:
        items = await crawler(session, st, fetched_at=fetched_at, emit=emit)
        out = items
        st.items_done = len(out)
        st.status = "ok"
    except Exception as e:
        st.status = "failed"
        st.last_error = str(e)
        log(f"❌ {name} failed: {e}")
    finally:
        if _mysql_available():
            try:
                if mysql_conn is not None:
                    # Rows not touched this run (same source) become soft-deleted.
                    _mysql_mark_deleted(mysql_conn, name, run_started_utc_naive)
                    mysql_conn.commit()
                elif st.status == "ok" and len(out) == 0:
                    # Successful crawl returned zero items: nothing was upserted; still mark stale rows.
                    c = _mysql_connect()
                    try:
                        _mysql_mark_deleted(c, name, run_started_utc_naive)
                        c.commit()
                    finally:
                        c.close()
            finally:
                if mysql_conn is not None:
                    mysql_conn.close()
        st.finished_at = time.perf_counter()

    meta = {
        "source": name,
        "scraped_at": utc_now_iso(),
        "status": st.status,
        "error": st.last_error,
        "pages_done": st.pages_done,
        "pages_total": st.pages_total,
        "items": len(out),
        "elapsed_seconds": round(st.elapsed_s(), 3),
    }

    payload = {"meta": meta, "items": out}
    _safe_dump_json(paths.raw_json, payload, pretty=True)

    norm_rows = _batch_to_rows(name, out, fetched_at)
    norm_doc = {
        "source": name,
        "generated_at": utc_now_iso(),
        "run_meta": meta,
        "count": len(norm_rows),
        "courses": [_json_ready_row(r) for r in norm_rows],
    }
    _safe_dump_json(paths.normalized_json, norm_doc, pretty=True)
    _write_courses_csv(paths.normalized_csv, norm_rows)


async def main_async(selected: list[str]):
    for s in selected:
        if s not in CRAWLERS:
            raise SystemExit(f"Unknown source {s!r}. Choose from: {list(CRAWLERS.keys())}")

    if _mysql_available():
        log(f"MySQL enabled: {MYSQL_USER}@{MYSQL_HOST}:{MYSQL_PORT}/{MYSQL_DATABASE}")
    else:
        log("MySQL disabled: set MYSQL_HOST (or add it to .env) to enable DB sync")

    out_dir = OUTPUT_DIR
    raw_dir = out_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    outputs: dict[str, SourceOutputs] = {}
    for name in CRAWLERS:
        stem = SOURCE_STEM[name]
        outputs[name] = SourceOutputs(
            raw_json=raw_dir / f"{stem}.json",
            normalized_json=out_dir / f"{stem}.json",
            normalized_csv=out_dir / f"{stem}.csv",
        )

    log(f"Output directory: {out_dir.resolve()}")

    states = {name: SourceState(name=name) for name in selected}
    connector = aiohttp.TCPConnector(limit_per_host=CONCURRENCY, ssl=True)
    async with aiohttp.ClientSession(connector=connector) as session:
        rep = asyncio.create_task(_reporter(states))
        try:
            tasks = [
                asyncio.create_task(
                    _run_one_source(session, name, CRAWLERS[name], states[name], outputs[name])
                )
                for name in selected
            ]
            await asyncio.gather(*tasks)
        finally:
            rep.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await rep

    # Merge normalized rows from this run (for selected sources only).
    merged: list[dict[str, Any]] = []
    for name in selected:
        stem = SOURCE_STEM[name]
        p = out_dir / f"{stem}.json"
        if not p.exists():
            continue
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
            courses = doc.get("courses") if isinstance(doc, dict) else None
            if isinstance(courses, list):
                for c in courses:
                    if isinstance(c, dict):
                        merged.append(c)
        except Exception:
            log(f"⚠️  Could not read merged courses from {p}")

    all_doc = {
        "generated_at": utc_now_iso(),
        "sources": selected,
        "count": len(merged),
        "courses": merged,
    }
    _safe_dump_json(out_dir / "all.json", all_doc, pretty=True)
    # Re-build rows for CSV from JSON-ready dicts (strings/dicts only).
    _write_courses_csv(out_dir / "all.csv", merged)

    # Final summary
    ok = [s for s in states.values() if s.status == "ok"]
    failed = [s for s in states.values() if s.status == "failed"]
    log("DONE")
    for st in ok:
        log(f"✅ {st.name}: {st.items_done} items in {st.elapsed_s():.1f}s -> {st.output_file}")
    for st in failed:
        log(f"❌ {st.name}: {st.last_error} ({st.elapsed_s():.1f}s) -> {st.output_file}")
    log(f"📦 Merged: {len(merged)} courses -> {out_dir / 'all.json'} + {out_dir / 'all.csv'}")


def _parse_sources_cli(argv: list[str]) -> list[str] | None:
    if "--sources" not in argv:
        return None
    i = argv.index("--sources")
    if i + 1 >= len(argv):
        raise SystemExit("Missing value for --sources (comma separated or 'all')")
    v = argv[i + 1].strip()
    if v.lower() == "all":
        return list(CRAWLERS.keys())
    return [x.strip() for x in v.split(",") if x.strip()]


if __name__ == "__main__":
    import contextlib

    cli_sources = _parse_sources_cli(sys.argv)
    selected = _resolve_selected_sources(cli_sources)
    asyncio.run(main_async(selected))

