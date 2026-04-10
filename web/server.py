"""
Iranian Courses Central — local preview: FastAPI + static UI over the `course_hub` MySQL database.

Install (from repo root):
  py -m pip install -r web/requirements.txt

Run:
  py web/server.py

Open http://127.0.0.1:8765/ — without MySQL the UI still loads and shows setup hints.
"""

from __future__ import annotations

import csv
import io
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import pymysql
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pymysql.cursors import SSDictCursor


def _resolve_paths() -> tuple[Path, Path]:
    """(web_static_dir, project_root_for_dotenv)."""
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        os.chdir(exe_dir)
        meipass = Path(getattr(sys, "_MEIPASS", exe_dir))
        return meipass / "web", exe_dir
    base = Path(__file__).resolve().parent
    return base, base.parent


BASE_DIR, PROJECT_ROOT = _resolve_paths()


def _load_dotenv() -> None:
    def _strip_quotes(v: str) -> str:
        v = v.strip()
        if len(v) >= 2 and ((v[0] == v[-1] == '"') or (v[0] == v[-1] == "'")):
            return v[1:-1]
        return v

    for p in (PROJECT_ROOT / ".env", Path.cwd() / ".env"):
        if not p.exists():
            continue
        for line in p.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            if s.lower().startswith("$env:"):
                s = s[5:].strip()
            if s.lower().startswith("set "):
                s = s[4:].strip()
            k, v = s.split("=", 1)
            k = k.strip().rstrip(":")
            v = _strip_quotes(v)
            if k and os.environ.get(k) is None:
                os.environ[k] = v


_load_dotenv()


def _mysql_params() -> dict[str, Any] | None:
    host = os.environ.get("MYSQL_HOST")
    if not host:
        return None
    return dict(
        host=host,
        port=int(os.environ.get("MYSQL_PORT", "3306")),
        user=os.environ.get("MYSQL_USER", "root"),
        password=os.environ.get("MYSQL_PASSWORD", ""),
        database=os.environ.get("MYSQL_DATABASE", "course_hub"),
        charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor,
    )


@contextmanager
def get_conn():
    p = _mysql_params()
    if not p:
        raise HTTPException(status_code=503, detail="MYSQL_HOST not configured")
    conn = pymysql.connect(**p)
    try:
        yield conn
    finally:
        conn.close()


app = FastAPI(title="Iranian Courses Central — Preview")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health")
def health():
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
        return {"ok": True, "db": True}
    except HTTPException:
        return {"ok": True, "db": False}
    except Exception as e:
        return {"ok": False, "db": False, "error": str(e)}


@app.get("/api/meta")
def meta():
    p = _mysql_params()
    if not p:
        return {
            "db": False,
            "total_courses": 0,
            "sources": [],
            "subjects": [],
            "hint": "Add MYSQL_HOST (and friends) to a .env file in the repo root, import sql/schema.sql, then restart.",
        }
    try:
        conn = pymysql.connect(**p)
    except Exception as e:
        return {
            "db": False,
            "total_courses": 0,
            "sources": [],
            "subjects": [],
            "error": str(e),
            "hint": "MySQL is configured but the connection failed. Check .env and that the server is running.",
        }
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT source, COUNT(*) AS n FROM courses WHERE is_deleted = 0 "
                    "GROUP BY source ORDER BY n DESC"
                )
                sources = [{"source": r["source"], "count": int(r["n"])} for r in cur.fetchall()]
                cur.execute("SELECT slug, label_fa FROM subjects ORDER BY sort_order, slug")
                subjects = [{"slug": r["slug"], "label": r["label_fa"]} for r in cur.fetchall()]
                cur.execute("SELECT COUNT(*) AS t FROM courses WHERE is_deleted = 0")
                total = int(cur.fetchone()["t"])
                cur.execute("SELECT COUNT(*) AS t FROM courses")
                rows_in_table = int(cur.fetchone()["t"])
                cur.execute("SELECT COUNT(*) AS t FROM courses WHERE is_deleted = 1")
                soft_deleted = int(cur.fetchone()["t"])
    except Exception as e:
        return {
            "db": False,
            "total_courses": 0,
            "sources": [],
            "subjects": [],
            "error": str(e),
        }
    return {
        "db": True,
        "total_courses": total,
        "courses_in_db": rows_in_table,
        "courses_soft_deleted": soft_deleted,
        "sources": sources,
        "subjects": subjects,
    }


ALLOWED_SORT = {
    "students": "students_count DESC, id DESC",
    "rating": "rating DESC, id DESC",
    "price_asc": "price_current ASC, id DESC",
    "price_desc": "price_current DESC, id DESC",
    "title": "title ASC",
    "new": "fetched_at DESC, id DESC",
}


def _course_filter_clauses(
    q: str | None,
    sources: str | None,
    subjects: str | None,
    is_free: int | None,
    price_max: float | None,
    rating_min: float | None,
    *,
    include_deleted: bool = False,
) -> tuple[list[str], list[Any], bool]:
    """Shared WHERE pieces for list + CSV (same semantics)."""
    conds: list[str] = ["1=1"]
    params: list[Any] = []

    if not include_deleted:
        conds.append("c.is_deleted = 0")

    if sources:
        sl = [s.strip() for s in sources.split(",") if s.strip()]
        if sl:
            conds.append(f"c.source IN ({','.join(['%s'] * len(sl))})")
            params.extend(sl)

    if is_free is not None:
        conds.append("c.is_free = %s")
        params.append(is_free)

    if price_max is not None:
        conds.append("(c.price_current IS NULL OR c.price_current <= %s)")
        params.append(price_max)

    if rating_min is not None:
        conds.append("(c.rating IS NOT NULL AND c.rating >= %s)")
        params.append(rating_min)

    if subjects:
        subj = [s.strip() for s in subjects.split(",") if s.strip()]
        if subj:
            conds.append(
                "EXISTS (SELECT 1 FROM course_subject cs "
                "JOIN subjects s ON s.id = cs.subject_id "
                "WHERE cs.course_id = c.id AND s.slug IN ("
                + ",".join(["%s"] * len(subj))
                + "))"
            )
            params.extend(subj)

    use_ft = False
    if q and len(q.strip()) >= 3:
        qn = q.strip()
        conds.append(
            "MATCH(c.title, c.description, c.search_blob) AGAINST (%s IN NATURAL LANGUAGE MODE)"
        )
        params.append(qn)
        use_ft = True
    elif q and len(q.strip()) >= 1:
        conds.append("c.title LIKE %s")
        params.append(f"%{q.strip()}%")

    return conds, params, use_ft


def _serialize_row_dates(row: dict[str, Any]) -> None:
    for k, v in list(row.items()):
        if hasattr(v, "isoformat"):
            row[k] = v.isoformat(sep=" ", timespec="seconds")


@app.get("/api/course/{course_id}")
def get_course(course_id: int):
    if not _mysql_params():
        raise HTTPException(status_code=503, detail="MySQL not configured")
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM courses WHERE id = %s LIMIT 1",
                (course_id,),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="course not found")
            cur.execute(
                """
                SELECT s.slug, s.label_fa
                FROM course_subject cs
                JOIN subjects s ON s.id = cs.subject_id
                WHERE cs.course_id = %s
                ORDER BY s.sort_order, s.slug
                """,
                (course_id,),
            )
            subj_rows = cur.fetchall()
    _serialize_row_dates(row)
    return {
        "course": row,
        "subjects": [{"slug": r["slug"], "label": r["label_fa"]} for r in subj_rows],
    }


CSV_COLUMNS = [
    "id",
    "source",
    "external_id",
    "title",
    "title_short",
    "url",
    "image_url",
    "price_current",
    "price_original",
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
    "fetched_at",
    "subject_slugs",
    "description",
]


@app.get("/api/courses/export.csv")
def export_courses_csv(
    q: str | None = Query(None, max_length=200),
    sources: str | None = Query(None),
    subjects: str | None = Query(None),
    is_free: int | None = Query(None, ge=0, le=1),
    price_max: float | None = None,
    rating_min: float | None = None,
    sort: str = Query("students"),
    include_deleted: bool = Query(False, description="Include soft-deleted rows"),
):
    """Stream all matching rows as CSV (UTF-8 with BOM for Excel). One DB pass, server-side cursor."""
    if not _mysql_params():
        return JSONResponse(
            {"detail": "MySQL not configured. Crawl with MYSQL_HOST set, or use output/*.csv from the crawler."},
            status_code=503,
        )
    conds, params, _use_ft = _course_filter_clauses(
        q, sources, subjects, is_free, price_max, rating_min, include_deleted=include_deleted
    )
    sort_sql = ALLOWED_SORT.get(sort, ALLOWED_SORT["students"])
    where_sql = " AND ".join(conds)

    select_sql = f"""
        SELECT c.id, c.source, c.external_id, c.title, c.title_short, c.url, c.image_url,
               c.price_current, c.price_original, c.currency, c.is_free, c.rating, c.rating_count,
               c.students_count, c.duration_minutes, c.duration_text, c.lessons_count, c.level,
               c.language, c.source_category, c.fetched_at, c.description,
               GROUP_CONCAT(DISTINCT s.slug ORDER BY s.slug SEPARATOR ';') AS subject_slugs
        FROM courses c
        LEFT JOIN course_subject cs ON cs.course_id = c.id
        LEFT JOIN subjects s ON s.id = cs.subject_id
        WHERE {where_sql}
        GROUP BY c.id
        ORDER BY {sort_sql}
    """

    def row_chunks() -> Iterator[bytes]:
        buf = io.StringIO()
        writer = csv.writer(buf)
        yield "\ufeff".encode("utf-8")
        writer.writerow(CSV_COLUMNS)
        chunk = buf.getvalue()
        buf.seek(0)
        buf.truncate(0)
        yield chunk.encode("utf-8")

        with get_conn() as conn:
            with conn.cursor(SSDictCursor) as cur:
                cur.execute(select_sql, params)
                while True:
                    rows = cur.fetchmany(400)
                    if not rows:
                        break
                    for r in rows:
                        subj = r.get("subject_slugs") or ""
                        if hasattr(r.get("fetched_at"), "isoformat"):
                            r["fetched_at"] = r["fetched_at"].isoformat(sep=" ", timespec="seconds")
                        writer.writerow(
                            [
                                r.get("id"),
                                r.get("source"),
                                r.get("external_id"),
                                r.get("title"),
                                r.get("title_short"),
                                r.get("url"),
                                r.get("image_url"),
                                r.get("price_current"),
                                r.get("price_original"),
                                r.get("currency"),
                                r.get("is_free"),
                                r.get("rating"),
                                r.get("rating_count"),
                                r.get("students_count"),
                                r.get("duration_minutes"),
                                r.get("duration_text"),
                                r.get("lessons_count"),
                                r.get("level"),
                                r.get("language"),
                                r.get("source_category"),
                                r.get("fetched_at"),
                                subj,
                                r.get("description") or "",
                            ]
                        )
                    out = buf.getvalue()
                    buf.seek(0)
                    buf.truncate(0)
                    if out:
                        yield out.encode("utf-8")

    filename = "courses_export.csv"
    return StreamingResponse(
        row_chunks(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/courses")
def list_courses(
    q: str | None = Query(None, max_length=200),
    sources: str | None = Query(None, description="Comma-separated source ids"),
    subjects: str | None = Query(None, description="Comma subject slugs"),
    is_free: int | None = Query(None, ge=0, le=1),
    price_max: float | None = None,
    rating_min: float | None = None,
    sort: str = Query("students", description="students|rating|price_asc|price_desc|title|new"),
    page: int = Query(1, ge=1),
    per_page: int = Query(48, ge=1, le=100),
    include_deleted: bool = Query(False),
):
    if not _mysql_params():
        return {
            "db": False,
            "total": 0,
            "page": page,
            "per_page": per_page,
            "pages": 1,
            "use_fulltext": False,
            "items": [],
        }

    sort_sql = ALLOWED_SORT.get(sort, ALLOWED_SORT["students"])
    offset = (page - 1) * per_page

    conds, params, use_ft = _course_filter_clauses(
        q, sources, subjects, is_free, price_max, rating_min, include_deleted=include_deleted
    )
    where_sql = " AND ".join(conds)

    count_sql = f"SELECT COUNT(*) AS n FROM courses c WHERE {where_sql}"
    select_sql = f"""
        SELECT c.id, c.source, c.external_id, c.title, c.title_short, c.description,
               c.url, c.image_url, c.price_current, c.price_original, c.currency,
               c.is_free, c.rating, c.rating_count, c.students_count, c.source_category,
               c.fetched_at
        FROM courses c
        WHERE {where_sql}
        ORDER BY {sort_sql}
        LIMIT %s OFFSET %s
    """

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(count_sql, params)
            total = int(cur.fetchone()["n"])

            list_params = list(params)
            list_params.extend([per_page, offset])
            cur.execute(select_sql, list_params)
            rows = cur.fetchall()

            ids = [int(r["id"]) for r in rows]
            subj_map: dict[int, list[str]] = {i: [] for i in ids}
            if ids:
                ph = ",".join(["%s"] * len(ids))
                cur.execute(
                    f"""SELECT cs.course_id, s.slug
                        FROM course_subject cs
                        JOIN subjects s ON s.id = cs.subject_id
                        WHERE cs.course_id IN ({ph})""",
                    ids,
                )
                for r in cur.fetchall():
                    subj_map.setdefault(int(r["course_id"]), []).append(str(r["slug"]))

    for r in rows:
        r["subject_slugs"] = subj_map.get(int(r["id"]), [])
        for k, v in list(r.items()):
            if hasattr(v, "isoformat"):
                r[k] = v.isoformat(sep=" ", timespec="seconds")

    return {
        "db": True,
        "total": total,
        "page": page,
        "per_page": per_page,
        "pages": max(1, (total + per_page - 1) // per_page),
        "use_fulltext": use_ft,
        "items": rows,
    }


app.mount("/static", StaticFiles(directory=str(BASE_DIR)), name="static")


@app.get("/")
def spa_index():
    return FileResponse(BASE_DIR / "index.html")


def main():
    import threading
    import time
    import webbrowser

    import uvicorn

    host = os.environ.get("PREVIEW_HOST", "127.0.0.1")
    port = int(os.environ.get("PREVIEW_PORT", "8765"))

    # Frozen .exe: open browser after listen (set OPEN_BROWSER=0 to skip).
    if os.environ.get("OPEN_BROWSER", "1" if getattr(sys, "frozen", False) else "0") == "1":

        def _open_browser():
            time.sleep(1.2)
            webbrowser.open(f"http://{host}:{port}/")

        threading.Thread(target=_open_browser, daemon=True).start()

    uvicorn.run(
        app,
        host=host,
        port=port,
        reload=False,
        log_level="info",
    )


if __name__ == "__main__":
    main()
