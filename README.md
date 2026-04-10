# Iranian Courses Central

**Iranian Courses Central** is a small toolkit around one **parallel crawler**: it pulls public course listings from multiple Iranian tutorial platforms, writes **normalized JSON + CSV** under `output/`, optionally syncs into a **MySQL** schema built for search and analytics, and ships a **local FastAPI + static UI** for fast browsing.

Use it as your **central reference catalog**—one place to snapshot what each provider exposes, merge it for spreadsheets or ML, and (when you want) query it like a product database.

---

## What you get

| Layer | What |
|--------|------|
| **Per site** | `output/raw/<site>.json` — native `meta` + `items` exactly as scraped. |
| **Per site (normalized)** | `output/<site>.json` + `output/<site>.csv` — same shape as the DB upsert (good for ETL). |
| **Merged** | `output/all.json` + `output/all.csv` — concatenation of every **selected** source from the current run. |
| **MySQL** | Upserts + `last_seen_at` / `is_deleted` soft-delete semantics (see `sql/schema.sql`). |
| **Web** | RTL UI: filters, grid/row layout, course detail (`#/c/<id>`), CSV export from DB (when MySQL is on). |

**Sources today (7):** `faradars`, `git_ir`, `hamamooz`, `sabzlearn`, `maktabkhooneh`, `7learn`, `quera`.  
Adding more is intentional — see [CONTRIBUTING.md](CONTRIBUTING.md).

---

## Requirements

- **Python 3.10+** on your PATH as `python` or `py`
- **Network** to the sites you enable (some may block or time out — others still succeed)
- **MySQL 8+** (optional) if you want the DB + web search

---

## 1) Install — crawler

From the repository root:

```powershell
cd path\to\classcentral-crawler
py -m pip install -r requirements.txt
```

---

## 2) Run — crawl & save

```powershell
py .\unified_crawler.py
```

- With **`MYSQL_HOST` unset**: you still get **all `output/` files**; no database writes.
- With **`.env` configured** (see below): each batch is **upserted** into MySQL; after the run, rows missing from that crawl are **soft-deleted** for that `source`.

### Choose sources

**CLI (overrides env):**

```powershell
py .\unified_crawler.py --sources faradars,hamamooz,sabzlearn
py .\unified_crawler.py --sources all
```

**`.env` (no CLI flag):**

```env
CRAWL_SOURCES=all
# or
CRAWL_SOURCES=faradars,quera
# or disable a few:
CRAWL_DISABLE=git_ir,maktabkhooneh
```

### Maktabkhooneh: “import from file” (not mystical “offline mode”)

Sometimes the live API is slow, blocked, or you already saved a dump. Set:

```env
MAKTABKHOONEH_IMPORT_JSON=E:\path\to\maktab-export.json
```

The crawler **reads that file instead of paginating HTTP** — same normalization + MySQL path as usual.  
(Legacy alias `MAKTABKHOONEH_JSON_PATH` still works.)

### 7learn & Quera detail fetching (be polite)

Detail enrichment uses extra HTTP requests. Tune in `.env`:

```env
DETAIL_CONCURRENCY_7LEARN=5
DETAIL_CONCURRENCY_QUERA=4
DETAIL_REQUEST_PAUSE_MS=120
ENABLE_DETAIL_FETCH=1
```

Lower concurrency + a few ms pause reduces burst traffic and **429** risk.

---

## 3) Optional — MySQL

### Create DB + seed subjects

```powershell
mysql -u root < .\sql\schema.sql
mysql -u root course_hub < .\sql\seed_subjects.sql
```

### Configure `.env`

Copy `.env.example` → `.env` and set at least:

```env
MYSQL_HOST=127.0.0.1
MYSQL_PORT=3306
MYSQL_USER=root
MYSQL_PASSWORD=
MYSQL_DATABASE=course_hub
```

### Existing DB missing soft-delete columns

```sql
USE course_hub;
ALTER TABLE courses
  ADD COLUMN last_seen_at DATETIME NULL AFTER fetched_at,
  ADD COLUMN is_deleted TINYINT(1) NOT NULL DEFAULT 0 AFTER last_seen_at;
CREATE INDEX idx_deleted ON courses (is_deleted);
CREATE INDEX idx_last_seen ON courses (last_seen_at);
```

---

## 4) Install & run — web preview

```powershell
py -m pip install -r web\requirements.txt
py .\web\server.py
```

Open **http://127.0.0.1:8765/**

- **Without MySQL**, the UI **still loads** and explains how to connect; use `output/*.csv` / `all.json` meanwhile.
- **With MySQL**, you get live search, filters, detail pages, and **CSV export** of the filtered result set (`/api/courses/export.csv`).

---

## Configuration cheat sheet (`.env`)

| Variable | Purpose |
|----------|---------|
| `OUTPUT_DIR` | Output root (default `output`). |
| `CRAWL_SOURCES` | `all` or comma list of source keys. |
| `CRAWL_DISABLE` | Comma list to skip. |
| `MYSQL_*` | Database connection (optional). |
| `CONCURRENCY`, `HTTP_TIMEOUT` | Global HTTP client limits. |
| `ENABLE_DETAIL_FETCH` | `0` to skip per-course HTML fetches (7learn/Quera). |
| `DETAIL_CONCURRENCY_*`, `DETAIL_REQUEST_PAUSE_MS` | Gentler detail scraping. |
| `MAKTABKHOONEH_IMPORT_JSON` | File import instead of live API for Maktabkhooneh. |
| `PREVIEW_HOST`, `PREVIEW_PORT`, `OPEN_BROWSER` | Web server binding / auto-open. |

---

## Repository layout (`Iranian Courses Central`)

```
unified_crawler.py    # entrypoint — crawl + output + optional MySQL
requirements.txt      # crawler deps
sql/                  # schema + seed
web/                  # FastAPI + static UI
output/               # generated (gitignored except .gitkeep)
CONTRIBUTING.md       # how to add a source
```

---

## Troubleshooting

| Symptom | Likely fix |
|---------|------------|
| Empty `git_ir` / timeouts | Provider or network block — use `CRAWL_DISABLE=git_ir` or `--sources` without it. |
| Quera **429** | Lower `DETAIL_CONCURRENCY_QUERA`, raise `DETAIL_REQUEST_PAUSE_MS`, or `ENABLE_DETAIL_FETCH=0`. |
| Web UI “no DB” banner | Set `MYSQL_HOST` in `.env`, import schema, restart `web/server.py`. |
| Web UI shows **0 courses** but MySQL is running | The list API only shows **`is_deleted = 0`**. Check `/api/meta`: if `courses_soft_deleted` equals `courses_in_db`, everything was soft-deleted (often from an earlier crawler bug where MySQL connected but **no rows were upserted** before `mark_deleted` ran — fixed in current `unified_crawler.py`). **Recover:** run `UPDATE courses SET is_deleted = 0;` (see `sql/maintenance_undo_soft_delete_all.sql`), then run a fresh crawl. |
| `last_seen_at` / `is_deleted` errors | Run the `ALTER TABLE` above on older databases. |

---

## License

No license file is bundled by default — add one before publishing if you open-source this repo publicly.

---

## [فارسی] Iranian Courses Central — مرکز دوره‌های ایرانی

متن اصلی README بالاتر به **English** است؛ این بخش **خلاصهٔ فارسی** برای شروع سریع است.

**Iranian Courses Central** یک ابزار یک‌پارچه برای **جمع‌آوری هم‌زمان** فهرست دوره‌های عمومی چند سایت آموزشی ایرانی است: خروجی **JSON و CSV** نرمال‌شده در پوشهٔ `output/`، در صورت نیاز **همگام‌سازی با MySQL** (جستجو و نرم‌افزارهای تحلیلی)، و یک **رابط وب محلی** (FastAPI + UI فارسی RTL).

### خروجی‌ها

| لایه | توضیح |
|------|--------|
| هر سایت (خام) | `output/raw/<site>.json` — دادهٔ بومی همان منبع (`meta` + `items`). |
| هر سایت (نرمال) | `output/<site>.json` و `output/<site>.csv` — همان ساختاری که برای دیتابیس استفاده می‌شود. |
| ترکیب همه در این اجرا | `output/all.json` و `output/all.csv`. |
| MySQL | درج/به‌روزرسانی + حذف نرم (`is_deleted`)؛ جزئیات در `sql/schema.sql`. |
| وب | فیلتر، جستجو، نمای شبکه/ردیف، صفحهٔ جزئیات (`#/c/<id>`)، خروجی CSV از DB وقتی MySQL متصل است. |

**منابع فعلی (۷):** `faradars`، `git_ir`، `hamamooz`، `sabzlearn`، `maktabkhooneh`، `7learn`، `quera`.

### پیش‌نیاز

- **Python 3.10+** (`py` یا `python`)
- **اینترنت** برای سایت‌هایی که فعال می‌کنید
- **MySQL 8+** (اختیاری) برای DB و UI جستجوگر

### نصب کراولر و اجرا

```powershell
cd مسیر\classcentral-crawler
py -m pip install -r requirements.txt
py .\unified_crawler.py
```

- اگر **`MYSQL_HOST`** در `.env` نباشد، فقط فایل‌های `output/` ساخته می‌شوند (بدون نوشتن در DB).
- با تنظیم `.env`، داده‌ها **به‌صورت دسته‌ای** در MySQL upsert می‌شوند و ردیف‌هایی که در این اجرا دیده نشوند برای آن `source` **نرم‌حذف** می‌شوند.

### انتخاب منابع (چه سایت‌هایی کراول شوند)

**خط فرمان (اولویت دارد بر `.env`):**

```powershell
py .\unified_crawler.py --sources faradars,hamamooz
py .\unified_crawler.py --sources all
```

**فقط از `.env`:**

```env
CRAWL_SOURCES=all
CRAWL_SOURCES=faradars,quera
CRAWL_DISABLE=git_ir
```

### مکتب‌خونه: ورود از فایل JSON

اگر API زنده کند است، قطع است، یا قبلاً خروجی ذخیره کرده‌اید:

```env
MAKTABKHOONEH_IMPORT_JSON=E:\path\to\export.json
```

(نام قدیمی `MAKTABKHOONEH_JSON_PATH` هنوز پشتیبانی می‌شود.)

### 7لرن و کوئرا — کم‌فشار کردن درخواست‌ها

صفحات جزئیات درخواست HTTP اضافه می‌زنند. در `.env` می‌توانید هم‌زمانی و مکث را کم کنید تا **۴۲۹** و فشار به سرور کمتر شود:

```env
DETAIL_CONCURRENCY_7LEARN=5
DETAIL_CONCURRENCY_QUERA=4
DETAIL_REQUEST_PAUSE_MS=120
```

### MySQL (اختیاری)

فایل نمونه: `.env.example` → کپی به `.env` و مقداردهی `MYSQL_*`.  
ایجاد دیتابیس و seed:

```powershell
mysql -u root < .\sql\schema.sql
mysql -u root course_hub < .\sql\seed_subjects.sql
```

### رابط وب

```powershell
py -m pip install -r web\requirements.txt
py .\web\server.py
```

آدرس: **http://127.0.0.1:8765/** — بدون MySQL هم صفحه باز می‌شود و راهنمای اتصال نشان داده می‌شود؛ تا آن زمان از `output/*.csv` استفاده کنید.

### مشارکت

افزودن منبع جدید: [CONTRIBUTING.md](CONTRIBUTING.md).

### عیب‌یابی کوتاه

| علامت | کار پیشنهادی |
|--------|----------------|
| `git_ir` خالی / تایم‌اوت | فیلترش کنید یا از `CRAWL_DISABLE` استفاده کنید. |
| کوئرا **429** | `DETAIL_CONCURRENCY_QUERA` و `DETAIL_REQUEST_PAUSE_MS` را ملایم‌تر کنید یا `ENABLE_DETAIL_FETCH=0`. |
| بنر «بدون DB» در وب | `MYSQL_HOST` در `.env`، اجرای اسکیما، ری‌استارت `web/server.py`. |
| MySQL روشن است ولی **۰ دوره** در وب | UI فقط `is_deleted=0` را نشان می‌دهد. اگر در `/api/meta` مقدار `courses_soft_deleted` با `courses_in_db` برابر است، همه حذف‌نرم شده‌اند (باگ قدیمی کراولر — در نسخهٔ فعلی `emit` اصلاح شده). بازیابی: `UPDATE courses SET is_deleted = 0;` (فایل `sql/maintenance_undo_soft_delete_all.sql`) سپس کراول تازه. |
| خطای ستون `last_seen_at` | بلوک `ALTER TABLE` در بخش انگلیسی README را روی دیتابیس قدیمی اجرا کنید. |
