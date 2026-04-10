# Contributing to Iranian Courses Central

Thanks for helping the project. The design goal is **one obvious pipeline**: `unified_crawler.py` → `output/` files → optional MySQL → optional `web/` preview.

## Adding a new source

1. **Implement** `async def crawl_<name>(session, st, *, fetched_at, emit=None) -> list[dict]`  
   - Return **provider-native dicts** (what the site/API gives you).  
   - Call `await emit(batch)` whenever you have a batch and MySQL is enabled (same pattern as existing sources).

2. **Map to DB rows** — add `_rows_from_<name>(items, fetched_at) -> list[dict]` using `_row_common(...)` and the same column names as `_mysql_upsert_courses`.

3. **Register** the source in:
   - `CRAWLERS` dict
   - `SOURCE_STEM` dict (used for `output/<stem>.json` filenames; use `[a-z0-9_]+`).

4. **Document** new env vars (if any) in `.env.example` and `README.md`.

5. **Respect the remote site**: prefer pagination, retries, and conservative detail-fetch concurrency. Do not hammer APIs.

## Code style

- Keep dependencies minimal (stdlib + `aiohttp` + `pymysql` for the crawler).
- Prefer clear logs over silent failures; one source failing must not break others.
