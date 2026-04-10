const $ = (id) => document.getElementById(id);

/** localStorage key — Iranian Courses Central (short prefix: icc) */
const VIEW_STORAGE = "icc_view_mode";

function qs() {
  const p = new URLSearchParams(location.search);
  return {
    q: p.get("q") || "",
    sources: new Set((p.get("sources") || "").split(",").filter(Boolean)),
    subjects: new Set((p.get("subjects") || "").split(",").filter(Boolean)),
    is_free: p.get("is_free") === "1",
    sort: p.get("sort") || "students",
    page: Math.max(1, parseInt(p.get("page") || "1", 10)),
  };
}

function setQs(state) {
  const p = new URLSearchParams();
  if (state.q) p.set("q", state.q);
  if (state.sources.size) p.set("sources", [...state.sources].join(","));
  if (state.subjects.size) p.set("subjects", [...state.subjects].join(","));
  if (state.is_free) p.set("is_free", "1");
  if (state.sort && state.sort !== "students") p.set("sort", state.sort);
  if (state.page && state.page !== 1) p.set("page", String(state.page));
  const s = p.toString();
  history.replaceState(null, "", s ? `${location.pathname}?${s}` : location.pathname);
}

function parseRoute() {
  const raw = (location.hash || "#/").replace(/^#/, "") || "/";
  if (raw.startsWith("/c/")) {
    const id = parseInt(raw.slice(3), 10);
    return { type: "course", id: Number.isFinite(id) ? id : null };
  }
  return { type: "list" };
}

function navCourse(id) {
  location.hash = `#/c/${id}`;
}

function chip(label, value, setRef) {
  const el = document.createElement("button");
  el.type = "button";
  el.className = "chip" + (setRef.has(value) ? " on" : "");
  el.textContent = label;
  el.addEventListener("click", () => {
    if (setRef.has(value)) setRef.delete(value);
    else setRef.add(value);
    el.classList.toggle("on");
  });
  return el;
}

function fmtPrice(row) {
  if (row.is_free) return "رایگان";
  if (row.price_current == null) return "—";
  const n = Math.round(Number(row.price_current));
  return n.toLocaleString("fa-IR") + " " + (row.currency || "IRR");
}

/** Query string for API (filters only; no pagination). */
function courseFilterParams(state) {
  const p = new URLSearchParams();
  if (state.q) p.set("q", state.q);
  if (state.sources.size) p.set("sources", [...state.sources].join(","));
  if (state.subjects.size) p.set("subjects", [...state.subjects].join(","));
  if (state.is_free) p.set("is_free", "1");
  if (state.sort) p.set("sort", state.sort);
  return p;
}

function csvHref(state) {
  const p = courseFilterParams(state);
  return `/api/courses/export.csv?${p.toString()}`;
}

let metaSubjectLabels = new Map();
let listState = null;
let dbOnline = false;
/** Last /api/meta payload (for empty-list hints). */
let lastMeta = null;
let viewMode = localStorage.getItem(VIEW_STORAGE) === "rows" ? "rows" : "grid";

function setViewMode(mode) {
  viewMode = mode === "rows" ? "rows" : "grid";
  localStorage.setItem(VIEW_STORAGE, viewMode);
  $("btn-grid").classList.toggle("seg__btn--active", viewMode === "grid");
  $("btn-rows").classList.toggle("seg__btn--active", viewMode === "rows");
  const root = $("course-list");
  root.classList.toggle("courses--grid", viewMode === "grid");
  root.classList.toggle("courses--rows", viewMode === "rows");
}

function buildCard(row) {
  const card = document.createElement("article");
  card.className = "course-card";
  card.dataset.id = String(row.id);

  const media = document.createElement("div");
  media.className = "media-169";
  if (row.image_url) {
    const img = document.createElement("img");
    img.loading = "lazy";
    img.alt = "";
    img.src = row.image_url;
    img.addEventListener("error", () => {
      img.remove();
      const ph = document.createElement("div");
      ph.className = "media-169__ph";
      ph.textContent = "بدون تصویر";
      media.appendChild(ph);
    });
    media.appendChild(img);
  } else {
    const ph = document.createElement("div");
    ph.className = "media-169__ph";
    ph.textContent = "بدون تصویر";
    media.appendChild(ph);
  }

  const body = document.createElement("div");
  body.className = "course-card__body";

  const title = document.createElement("h2");
  title.className = "course-card__title";
  title.textContent = row.title;

  const meta = document.createElement("div");
  meta.className = "course-card__meta";
  const src = document.createElement("strong");
  src.textContent = row.source;
  meta.appendChild(src);
  const sep = () => {
    const s = document.createElement("span");
    s.className = "muted";
    s.textContent = " · ";
    return s;
  };
  meta.appendChild(sep());
  meta.appendChild(document.createTextNode(fmtPrice(row)));
  if (row.rating != null) {
    meta.appendChild(sep());
    meta.appendChild(document.createTextNode(`★ ${row.rating}`));
  }
  if (row.students_count != null) {
    meta.appendChild(sep());
    meta.appendChild(
      document.createTextNode(`${Number(row.students_count).toLocaleString("fa-IR")} نفر`)
    );
  }

  const tags = document.createElement("div");
  tags.className = "course-card__tags";
  (row.subject_slugs || []).slice(0, 6).forEach((slug) => {
    const t = document.createElement("span");
    t.className = "tag-pill";
    t.textContent = metaSubjectLabels.get(slug) || slug;
    tags.appendChild(t);
  });

  const actions = document.createElement("div");
  actions.className = "course-card__actions";
  const detailBtn = document.createElement("button");
  detailBtn.type = "button";
  detailBtn.className = "btn btn--primary";
  detailBtn.textContent = "جزئیات";
  detailBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    navCourse(row.id);
  });
  const ext = document.createElement("a");
  ext.className = "btn btn--ext";
  ext.href = row.url;
  ext.target = "_blank";
  ext.rel = "noreferrer";
  ext.textContent = "↗";
  ext.title = "سایت ارائه‌دهنده";
  ext.addEventListener("click", (e) => e.stopPropagation());
  actions.appendChild(detailBtn);
  actions.appendChild(ext);

  body.appendChild(title);
  body.appendChild(meta);
  if (tags.children.length) body.appendChild(tags);
  body.appendChild(actions);

  card.appendChild(media);
  card.appendChild(body);

  card.addEventListener("click", () => navCourse(row.id));
  return card;
}

function escapeHtml(s) {
  return String(s)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

async function fetchMeta() {
  const r = await fetch("/api/meta");
  if (!r.ok) throw new Error("meta failed");
  return r.json();
}

async function fetchCourses(state) {
  const p = courseFilterParams(state);
  p.set("page", String(state.page));
  p.set("per_page", "48");
  const r = await fetch(`/api/courses?${p.toString()}`);
  if (!r.ok) throw new Error("courses failed");
  return r.json();
}

async function fetchCourse(id) {
  const r = await fetch(`/api/course/${id}`);
  if (r.status === 404) return null;
  if (!r.ok) throw new Error("course failed");
  return r.json();
}

async function renderList() {
  const state = listState;
  $("apply").disabled = true;
  $("course-list").innerHTML = "";
  $("summary").textContent = "در حال دریافت…";
  try {
    state.q = $("q").value.trim();
    state.is_free = $("is_free").checked;
    state.sort = $("sort").value;
    setQs(state);

    if (dbOnline) $("csv-link").setAttribute("href", csvHref(state));

    const data = await fetchCourses(state);
    if (data.db === false) {
      $("summary").textContent =
        "پایگاه داده متصل نیست — فایل‌های CSV/JSON را در پوشه‌ی output/ ببینید یا MYSQL_HOST را در .env بگذارید.";
      return;
    }
    const total = data.total || 0;
    let summaryText = `${total.toLocaleString("fa-IR")} نتیجه${
      data.use_fulltext ? " · جستجوی متنی" : ""
    }`;
    const noFilters =
      !state.q &&
      state.sources.size === 0 &&
      state.subjects.size === 0 &&
      !state.is_free;
    if (total === 0 && noFilters && lastMeta && lastMeta.db === true) {
      const inDb = lastMeta.courses_in_db ?? 0;
      const soft = lastMeta.courses_soft_deleted ?? 0;
      if (inDb === 0) {
        summaryText +=
          " — جدول courses خالی است. کراولر را با همان .env (MYSQL_HOST) اجرا کنید: py .\\unified_crawler.py";
      } else if (soft > 0 && lastMeta.total_courses === 0) {
        summaryText += ` — همهٔ ${inDb.toLocaleString("fa-IR")} ردیف به‌صورت «حذف نرم» علامت خورده‌اند (is_deleted=1). یک کراول کامل موفق دوباره اجرا کنید یا در MySQL بررسی کنید.`;
      }
    }
    $("summary").textContent = summaryText;
    $("pageinfo").textContent = `${data.page} / ${data.pages}`;

    $("prev").disabled = data.page <= 1;
    $("next").disabled = data.page >= data.pages;

    const frag = document.createDocumentFragment();
    data.items.forEach((row) => frag.appendChild(buildCard(row)));
    $("course-list").appendChild(frag);
  } catch (e) {
    $("summary").textContent = `خطا: ${e.message || e}`;
  } finally {
    $("apply").disabled = false;
  }
}

function renderDetailLoading() {
  $("detail-content").innerHTML = '<div class="detail-error">در حال بارگذاری…</div>';
}

function renderDetailError(msg) {
  $("detail-content").innerHTML = `<div class="detail-error">${escapeHtml(msg)}</div>`;
}

function renderDetail(data) {
  const c = data.course;
  const subjects = data.subjects || [];

  const hero = document.createElement("div");
  hero.className = "detail-hero";
  if (c.image_url) {
    const img = document.createElement("img");
    img.src = c.image_url;
    img.alt = "";
    img.addEventListener("error", () => {
      img.remove();
      const ph = document.createElement("div");
      ph.className = "detail-hero__ph";
      ph.textContent = "بدون تصویر";
      hero.appendChild(ph);
    });
    hero.appendChild(img);
  } else {
    const ph = document.createElement("div");
    ph.className = "detail-hero__ph";
    ph.textContent = "بدون تصویر";
    hero.appendChild(ph);
  }

  const head = document.createElement("div");
  head.className = "detail-head";
  const h1 = document.createElement("h1");
  h1.textContent = c.title || "—";

  const badges = document.createElement("div");
  badges.className = "detail-badges";
  const b1 = document.createElement("span");
  b1.className = "badge badge--accent";
  b1.textContent = c.source || "";
  badges.appendChild(b1);
  if (c.source_category) {
    const b2 = document.createElement("span");
    b2.className = "badge";
    b2.textContent = c.source_category;
    badges.appendChild(b2);
  }
  subjects.forEach((s) => {
    const b = document.createElement("span");
    b.className = "badge";
    b.textContent = s.label || s.slug;
    badges.appendChild(b);
  });

  head.appendChild(h1);
  head.appendChild(badges);

  const stats = document.createElement("div");
  stats.className = "detail-stats";
  const items = [
    ["قیمت", fmtPrice(c)],
    ["امتیاز", c.rating != null ? String(c.rating) : "—"],
    ["تعداد امتیاز", c.rating_count != null ? String(c.rating_count) : "—"],
    [
      "دانشجو",
      c.students_count != null ? Number(c.students_count).toLocaleString("fa-IR") : "—",
    ],
    ["مدت", c.duration_text || (c.duration_minutes ? `${c.duration_minutes} دقیقه` : "—")],
    ["درس‌ها", c.lessons_count != null ? String(c.lessons_count) : "—"],
    ["سطح", c.level || "—"],
  ];
  items.forEach(([k, v]) => {
    const box = document.createElement("div");
    box.className = "stat";
    box.innerHTML = `<div class="stat__k">${escapeHtml(k)}</div><div class="stat__v">${escapeHtml(
      v
    )}</div>`;
    stats.appendChild(box);
  });

  const desc = document.createElement("div");
  desc.className = "detail-desc";
  const text = (c.description || c.subtitle || "").trim() || "توضیحی ثبت نشده است.";
  desc.textContent = text;

  const cta = document.createElement("div");
  cta.className = "detail-cta";
  const open = document.createElement("a");
  open.className = "btn btn--primary";
  open.href = c.url;
  open.target = "_blank";
  open.rel = "noreferrer";
  open.textContent = "مشاهده در سایت ارائه‌دهنده";
  cta.appendChild(open);

  const wrap = document.createElement("div");
  wrap.appendChild(hero);
  wrap.appendChild(head);
  wrap.appendChild(stats);
  wrap.appendChild(desc);
  wrap.appendChild(cta);

  $("detail-content").innerHTML = "";
  $("detail-content").appendChild(wrap);
}

function showListShell() {
  $("view-list").classList.remove("hidden");
  $("view-detail").classList.add("hidden");
  $("view-detail").setAttribute("aria-hidden", "true");
}

function showDetailShell() {
  $("view-list").classList.add("hidden");
  $("view-detail").classList.remove("hidden");
  $("view-detail").setAttribute("aria-hidden", "false");
}

async function applyRoute() {
  const route = parseRoute();
  if (route.type === "course" && route.id != null) {
    showDetailShell();
    renderDetailLoading();
    try {
      const data = await fetchCourse(route.id);
      if (!data) renderDetailError("دوره پیدا نشد.");
      else renderDetail(data);
    } catch (e) {
      renderDetailError(e.message || String(e));
    }
    return;
  }

  showListShell();
}

async function boot() {
  listState = qs();
  $("q").value = listState.q;
  $("is_free").checked = listState.is_free;
  $("sort").value = listState.sort;

  const meta = await fetchMeta();
  lastMeta = meta;
  dbOnline = meta.db === true;
  const banner = $("db-banner");
  if (meta.db === false) {
    banner.classList.remove("hidden");
    banner.innerHTML =
      meta.error != null
        ? `<strong>خطای اتصال MySQL:</strong> ${escapeHtml(String(meta.error))}`
        : `<strong>پیش‌نمایش بدون پایگاه داده.</strong> برای جستجو در UI، در ریشه‌ی پروژه فایل <code>.env</code> بسازید و <code>MYSQL_HOST=127.0.0.1</code> (و بقیه) را بگذارید؛ سپس <code>py web/server.py</code> را دوباره اجرا کنید. خروجی‌های خام: پوشه‌ی <code>output/</code>.`
    $("meta").textContent = "بدون اتصال DB";
    const csvA = $("csv-link");
    csvA.removeAttribute("href");
    csvA.setAttribute("aria-disabled", "true");
    csvA.style.opacity = "0.45";
    csvA.style.pointerEvents = "none";
    csvA.title = "CSV در مرورگر نیاز به MySQL دارد — از output/all.csv استفاده کنید";
  } else {
    banner.classList.add("hidden");
    banner.textContent = "";
    const inDb = meta.courses_in_db ?? meta.total_courses;
    const soft = meta.courses_soft_deleted ?? 0;
    if (meta.total_courses === 0 && inDb > 0) {
      $("meta").textContent = `۰ دورهٔ فعال — ${inDb.toLocaleString("fa-IR")} ردیف در جدول (${soft.toLocaleString("fa-IR")} حذف‌نرم)`;
    } else {
      $("meta").textContent = `${meta.total_courses.toLocaleString("fa-IR")} دوره در پایگاه`;
    }
    const csvA = $("csv-link");
    csvA.setAttribute("href", csvHref(listState));
    csvA.removeAttribute("aria-disabled");
    csvA.style.opacity = "";
    csvA.style.pointerEvents = "";
    csvA.title = "";
  }

  metaSubjectLabels = new Map((meta.subjects || []).map((s) => [s.slug, s.label]));

  meta.sources.forEach((s) => {
    $("sources").appendChild(chip(`${s.source} (${s.count})`, s.source, listState.sources));
  });
  meta.subjects.forEach((s) => {
    $("subjects").appendChild(chip(s.label, s.slug, listState.subjects));
  });

  setViewMode(viewMode);

  $("btn-grid").addEventListener("click", () => {
    setViewMode("grid");
  });
  $("btn-rows").addEventListener("click", () => {
    setViewMode("rows");
  });

  $("apply").addEventListener("click", () => {
    listState.page = 1;
    if (parseRoute().type === "list") renderList();
    else location.hash = "#/";
  });

  $("reset").addEventListener("click", () => {
    location.href = location.pathname;
  });

  $("prev").addEventListener("click", () => {
    listState.page = Math.max(1, listState.page - 1);
    renderList();
  });

  $("next").addEventListener("click", () => {
    listState.page = listState.page + 1;
    renderList();
  });

  $("detail-back").addEventListener("click", () => {
    location.hash = "#/";
  });

  $("brand-link").addEventListener("click", (e) => {
    e.preventDefault();
    location.hash = "#/";
  });

  window.addEventListener("hashchange", async () => {
    await applyRoute();
    if (parseRoute().type === "list") await renderList();
  });

  if (dbOnline) $("csv-link").setAttribute("href", csvHref(listState));

  await applyRoute();
  if (parseRoute().type === "list") await renderList();
}

boot().catch((e) => {
  const el = $("summary");
  if (el) el.textContent = `خطا: ${e.message || e}`;
});
