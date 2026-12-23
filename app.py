"""Multi-School Management System — Supabase Version

Permanent cloud storage with Supabase (free Postgres).
Bulk SMS via Africa's Talking.

Setup:
1. Create a free project at https://supabase.com
2. Run schema_grading.sql (and your existing schema) in the Supabase SQL Editor
3. Add secrets in Streamlit Cloud

Run: streamlit run app.py
"""
import hashlib
import hmac
import html
import io
import os
import re
import uuid
from datetime import date, datetime, timedelta, timezone

import pandas as pd
import streamlit as st
import streamlit.components.v1 as components
from supabase import create_client, Client

def _favicon():
    try:
        from PIL import Image, ImageDraw
        im = Image.new("RGBA", (128, 128), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        d.polygon([(64, 6), (112, 34), (112, 94), (64, 122), (16, 94), (16, 34)], fill=(79, 70, 229, 255))
        d.polygon([(64, 92), (52, 84), (26, 88), (26, 50), (52, 46), (64, 54), (76, 46), (102, 50), (102, 88), (76, 84)],
                  fill=(255, 255, 255, 255))
        d.line([(32, 70), (48, 70), (54, 58), (62, 82), (70, 50), (78, 70), (96, 70)], fill=(79, 70, 229, 255), width=5,
               joint="curve")
        return im
    except Exception:  # noqa: BLE001
        return "🎓"


st.set_page_config(page_title="ElimuPulse - School Management", layout="wide", page_icon=_favicon())

# ---------------------------------------------------------------------------
# Supabase
# ---------------------------------------------------------------------------
SUPABASE_URL = os.getenv("SUPABASE_URL", "")
SUPABASE_KEY = os.getenv("SUPABASE_KEY", "")

def get_supabase() -> Client:
    if not SUPABASE_URL or not SUPABASE_KEY:
        st.error("Supabase not configured. Set SUPABASE_URL and SUPABASE_KEY in secrets.")
        st.stop()
    return _client()

@st.cache_resource(show_spinner=False)
def _client() -> Client:
    return create_client(SUPABASE_URL, SUPABASE_KEY)

sb = get_supabase()
fragment = getattr(st, "fragment", lambda f: f)   # partial reruns: widgets inside don't reload the whole app

def hash_password(password: str, salt: str | None = None) -> str:
    salt = salt or os.urandom(16).hex()
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 120_000).hex()
    return f"{salt}${digest}"

def verify_password(password: str, stored: str) -> bool:
    try:
        salt, _ = stored.split("$", 1)
        return hmac.compare_digest(hash_password(password, salt), stored)
    except Exception:
        return False

def seed_if_empty():
    """Create demo data if the schools table is empty."""
    res = sb.table("schools").select("id").limit(1).execute()
    if res.data:
        return
    schools = [
        {"id": "sch001", "name": "Green Valley Primary", "level": "Primary", "code": "GVP", "active": True},
        {"id": "sch002", "name": "Sunrise JSS", "level": "JSS", "code": "SJS", "active": True},
        {"id": "sch003", "name": "Hilltop Senior School", "level": "Senior", "code": "HSS", "active": True},
    ]
    sb.table("schools").insert(schools).execute()

    import secrets
    _pw = {k: secrets.token_urlsafe(9) for k in ("superadmin", "admin_primary", "admin_jss", "admin_senior")}
    st.session_state["seed_passwords"] = _pw

    def hp(p):
        return hash_password(p)

    users = [
        {"username": "superadmin", "password_hash": hp(_pw["superadmin"]), "role": "SuperAdmin", "school_id": None},
        {"username": "admin_primary", "password_hash": hp(_pw["admin_primary"]), "role": "SchoolAdmin", "school_id": "sch001"},
        {"username": "admin_jss", "password_hash": hp(_pw["admin_jss"]), "role": "SchoolAdmin", "school_id": "sch002"},
        {"username": "admin_senior", "password_hash": hp(_pw["admin_senior"]), "role": "SchoolAdmin", "school_id": "sch003"},
    ]
    sb.table("users").insert(users).execute()

if not st.session_state.get("_seeded"):
    seed_if_empty()
    st.session_state["_seeded"] = True
if st.session_state.get("seed_passwords"):
    st.warning("First run: demo accounts created. Save these passwords now; they are shown once.")
    st.json(st.session_state["seed_passwords"])

# ---------------------------------------------------------------------------
# SMS (Africa's Talking)
# ---------------------------------------------------------------------------
AT_USERNAME = os.getenv("AT_USERNAME", "sandbox")
AT_API_KEY = os.getenv("AT_API_KEY", "")

def send_bulk_sms(recipients: list[str], message: str, school_id: str | None = None) -> dict:
    if not AT_API_KEY:
        return {"success": False, "error": "Set AT_API_KEY in secrets."}
    try:
        import africastalking
        africastalking.initialize(AT_USERNAME, AT_API_KEY)
        sms = africastalking.SMS
        response = sms.send(message, recipients)
        sb.table("sms_log").insert({
            "id": str(uuid.uuid4())[:8],
            "school_id": school_id,
            "recipients": ",".join(recipients),
            "message": message,
            "sent_at": str(date.today()),
            "status": "sent"
        }).execute()
        return {"success": True, "response": response}
    except Exception as e:
        return {"success": False, "error": str(e)}

# ---------------------------------------------------------------------------
# Grading module: subjects -> tasks -> marks, KNEC project groups & portfolios
# (tables are created by schema_grading.sql)
# ---------------------------------------------------------------------------
BUCKET = "portfolios"          # private Supabase Storage bucket
MAX_UPLOAD_MB = 50             # Supabase free plan per-file limit
# ---- uploads: one place for the rules (begin) -----------------------------
PHOTO_MAX_MB = 10      # photos
VIDEO_MAX_MB = 200     # short videos - the storage buckets must allow 200 MB too (see schema_media.sql)
DOC_MAX_MB = 50        # PDFs, Office files, CSV / Excel, zip, audio
PHOTO_EXT = ["jpg", "jpeg", "png", "webp", "gif", "heic"]
VIDEO_EXT = ["mp4", "mov", "webm", "m4v"]
DOC_EXT = ["pdf", "doc", "docx", "ppt", "pptx", "xls", "xlsx", "csv", "tsv", "txt", "rtf", "odt", "ods", "odp",
           "zip", "mp3", "m4a", "wav"]
ALLOWED_EXT = PHOTO_EXT + VIDEO_EXT + DOC_EXT
LIMITS_TEXT = (f"Photos up to {PHOTO_MAX_MB} MB · short videos up to {VIDEO_MAX_MB} MB · "
               f"PDF, Word, Excel, CSV, PowerPoint and other documents up to {DOC_MAX_MB} MB")
KIND_LABEL = {"photo": "Photo", "video": "Video", "doc": "Document", "link": "Link"}
KIND_LIMIT_MB = {"photo": PHOTO_MAX_MB, "video": VIDEO_MAX_MB, "doc": DOC_MAX_MB}
KIND_COLOR = {"photo": "#db2777", "video": "#7c3aed", "doc": "#2563eb", "link": "#0891b2"}
KIND_ICON = {"photo": "🖼️", "video": "🎬", "doc": "📄", "link": "🔗"}


def ext_of(name) -> str:
    name = str(name or "")
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def file_kind(name) -> str:
    ext = ext_of(name)
    return "photo" if ext in PHOTO_EXT else "video" if ext in VIDEO_EXT else "doc" if ext in DOC_EXT else ""


def size_text(n) -> str:
    n = int(n or 0)
    if n <= 0:
        return ""
    return f"{n / 1048576:.1f} MB" if n >= 1048576 else f"{n / 1024:.0f} KB"


def check_files(files) -> list:
    """Returns [(file, kind)] for the uploads that pass; an error is shown for each one that does not."""
    ok = []
    for f in files or []:
        kind = file_kind(f.name)
        if not kind:
            st.error(f"{f.name}: this file type is not allowed. Use photos, short videos, PDF, Word, Excel, CSV or PowerPoint.")
            continue
        limit = KIND_LIMIT_MB[kind]
        if f.size > limit * 1024 * 1024:
            st.error(f"{f.name} is {size_text(f.size)}. {KIND_LABEL[kind]}s must be {limit} MB or smaller - skipped.")
            continue
        ok.append((f, kind))
    return ok


@st.cache_data(ttl=3000, show_spinner=False)
def bucket_url(bucket: str, path: str):
    return _sign(bucket, path, 3600)


@st.cache_data(ttl=900, show_spinner=False)
def table_preview(url: str, ext: str):
    if ext in ("csv", "tsv"):
        return pd.read_csv(url, nrows=30, sep="\t" if ext == "tsv" else ",", on_bad_lines="skip",
                           encoding_errors="replace")
    return pd.read_excel(url, nrows=30)


def kind_badge(kind: str, ext: str = "") -> str:
    label = ext.upper() if ext else KIND_LABEL.get(kind, "File")
    return (f'<span class="kbadge" style="background:{KIND_COLOR.get(kind, "#64748b")}">'
            f'{KIND_ICON.get(kind, "📎")} {html.escape(label)}</span>')


def media_strip(items: list):
    counts = {"photo": 0, "video": 0, "doc": 0}
    total = 0
    for it in items:
        k = file_kind(it.get("file_name")) if it.get("file_path") else ""
        if k in counts:
            counts[k] += 1
        total += int(it.get("size_bytes") or 0)
    tiles = [("mstat-photo", "🖼️ Photos", counts["photo"]), ("mstat-video", "🎬 Videos", counts["video"]),
             ("mstat-doc", "📄 Documents", counts["doc"]),
             ("mstat-store", "💾 Storage used", size_text(total) or "0 MB")]
    st.markdown('<div class="mstrip">' + "".join(
        f'<div class="mstat {c}"><span>{label}</span><b>{v}</b></div>' for c, label, v in tiles) + "</div>",
        unsafe_allow_html=True)


def media_preview(url: str, name: str, kind: str):
    ext = ext_of(name)
    if kind == "photo":
        st.image(url, use_container_width=True)
    elif kind == "video":
        st.video(url)
    elif ext == "pdf":
        components.html(f'<iframe src="{html.escape(url)}" style="width:100%;height:460px;border:0;'
                        f'border-radius:12px;background:#fff"></iframe>', height=470)
    elif ext in ("csv", "tsv", "xls", "xlsx"):
        try:
            st.dataframe(table_preview(url, ext), use_container_width=True, hide_index=True)
            st.caption("Preview: first 30 rows. Open the file for the full sheet.")
        except Exception:  # noqa: BLE001
            st.caption("No preview for this spreadsheet - open the file instead.")
    else:
        st.caption("No preview for this type - open the file to view it.")


def item_card(m: dict, url, meta: str, key: str, actions=None):
    """One library / portfolio item: coloured type badge, title, details, optional preview, actions."""
    name = m.get("file_name") or ""
    kind = file_kind(name) if m.get("file_path") else "link"
    badge = kind_badge("link") if kind == "link" else kind_badge(kind, ext_of(name))
    with st.container(border=True):
        st.markdown(f'{badge} &nbsp;**{html.escape(str(m.get("title") or name))}**', unsafe_allow_html=True)
        line = " · ".join(x for x in [name, size_text(m.get("size_bytes")), meta] if x)
        if line:
            st.markdown(f'<div class="fmeta">{html.escape(line)}</div>', unsafe_allow_html=True)
        if m.get("description"):
            st.write(m["description"])
        if not url:
            st.warning("Could not create a view link for this item.")
        else:
            if kind != "link" and st.checkbox("👁️ Preview", key=f"pv_{key}"):
                media_preview(url, name, kind)
            st.markdown(f"[Open file ↗]({url})" if kind != "link" else f"[Open link ↗]({url})")
        if actions:
            actions()
# ---- uploads: one place for the rules (end) ------------------------------
TASK_TYPES = ["Class Task", "Test", "Exam", "Assignment"]   # grading only; KNEC projects live in their own module
TERMS = ["Term 1", "Term 2", "Term 3"]
# CBC performance levels: (minimum %, code, meaning). Edit to match your school policy.
LEVELS = [
    (75, "EE", "Exceeding Expectation"),
    (50, "ME", "Meeting Expectation"),
    (25, "AE", "Approaching Expectation"),
    (0, "BE", "Below Expectation"),
]


# Grades 7-9 (JSS) use the 8-level CBC scale.
LEVELS_8 = [(90, "EE1", "Exceeding Expectation 1"), (75, "EE2", "Exceeding Expectation 2"),
            (58, "ME1", "Meeting Expectation 1"), (41, "ME2", "Meeting Expectation 2"),
            (31, "AE1", "Approaching Expectation 1"), (21, "AE2", "Approaching Expectation 2"),
            (11, "BE1", "Below Expectation 1"), (0, "BE2", "Below Expectation 2")]


def grade_number(grade) -> int:
    m = re.search(r"(\d+)", str(grade or ""))
    return int(m.group(1)) if m else 0


def is_jss(grade) -> bool:
    g = str(grade or "")
    return (g.startswith("Grade") and grade_number(g) >= 7) or g.startswith("Form")


def level_for(pct, grade=None) -> str:
    """Performance level for a percentage. Pass the learner's grade so JSS gets the 8-level scale."""
    if pct is None or pd.isna(pct):
        return ""
    scale = LEVELS_8 if is_jss(grade) else LEVELS
    for floor, code, _ in scale:
        if pct >= floor:
            return code
    return scale[-1][1]


def level_legend() -> str:
    four = " · ".join(f"{c} ≥{f}%" for f, c, _ in LEVELS)
    eight = " · ".join(f"{c} ≥{f}%" for f, c, _ in LEVELS_8)
    return f"Grades 1–6: {four}  |  Grades 7–9: {eight}"


@st.cache_data(ttl=120, show_spinner=False)
def load(table: str, sid: str) -> list:
    """Cached read of a whole table for one school (cuts repeated DB calls)."""
    return sb.table(table).select("*").eq("school_id", sid).execute().data or []


def refresh():
    load.clear()


def load_ok(table: str, sid: str, msg: str) -> list:
    """Cached read with a friendly error."""
    try:
        return load(table, sid)
    except Exception as e:  # noqa: BLE001
        st.error(f"{msg}: {e}")
        return []


def safe(fn, msg: str):
    """Run a DB/storage call; show a friendly error instead of crashing the app."""
    try:
        return fn()
    except Exception as e:  # noqa: BLE001
        st.error(f"{msg}: {e}")
        return None


@st.cache_data(ttl=3000, show_spinner=False)
def signed_url(path: str) -> str | None:
    try:
        r = sb.storage.from_(BUCKET).create_signed_url(path, 3600)
        url = r.get("signedURL") or r.get("signedUrl")
        if url and url.startswith("/"):
            url = f"{SUPABASE_URL}/storage/v1{url}"
        return url
    except Exception:  # noqa: BLE001
        return None


def roster_for(students: list, task: dict) -> list:
    """Students a task applies to (task grade blank = whole school)."""
    g = (task.get("grade") or "").strip().lower()
    if not g:
        return students
    return [s for s in students if (s.get("grade") or "").strip().lower() == g]


# ---------------------------------------------------------------------------
# KJSEA assessment PDFs (JSS only). Table: schema_kjsea.sql, files: portfolios bucket
# ---------------------------------------------------------------------------
KJSEA_CATEGORIES = ["Assessment paper", "Marking scheme", "Learner script", "Results / grading report",
                    "KNEC circular / guideline"]
KJSEA_NEEDS_SUBJECT = ["Learner script", "Results / grading report"]


def _kjsea_delete(d):
    if st.checkbox("Delete this PDF", key=f"kjdc_{d['id']}") and st.button("Confirm delete", key=f"kjd_{d['id']}"):
        if safe(lambda: sb.table("kjsea_documents").delete().eq("id", d["id"]).execute(),
                "Could not delete record") is not None:
            safe(lambda: sb.storage.from_(BUCKET).remove([d["file_path"]]), "Could not delete file")
            st.rerun()


def render_kjsea(school_id, subjects, username, kp="kj", edit=None, view=None):
    """edit / view are teacher permission rules; None means school admin (everything)."""
    sub_name = {s["id"]: s["name"] for s in subjects}
    grades = SCHOOL_LEVELS["JSS"]
    st.markdown("##### KJSEA assessment PDFs")
    msg = st.session_state.pop(f"{kp}_msg", None)
    if msg:
        st.success(msg)

    if edit is None or edit:
        with st.expander("⬆️ Upload a PDF", expanded=True):
            with st.form(f"{kp}_form", clear_on_submit=False):
                c1, c2, c3 = st.columns(3)
                cat = c1.selectbox("Category", KJSEA_CATEGORIES)
                grade = c2.selectbox("Grade", grades, index=len(grades) - 1)
                sub = c3.selectbox("Subject", [""] + list(sub_name),
                                   format_func=lambda i: sub_name.get(i, "All subjects"))
                c4, c5, c6 = st.columns(3)
                term = c4.selectbox("Term", TERMS)
                year = c5.number_input("Year", 2024, 2040, datetime.now(EAT).year)
                title = c6.text_input("Title (optional)")
                files = st.file_uploader("PDF files", type=["pdf"], accept_multiple_files=True,
                                         help=f"PDF only, up to {DOC_MAX_MB} MB each")
                if st.form_submit_button("Upload", type="primary"):
                    if not files:
                        st.error("Choose at least one PDF.")
                    elif not sub and cat in KJSEA_NEEDS_SUBJECT:
                        st.error(f"Choose a subject for: {cat}.")
                    elif edit is not None and not (sub and _rule_ok(edit, sub, grade)):
                        st.error("You can only upload for the subjects and grades assigned to you.")
                    else:
                        ok = 0
                        for f, _kind in check_files(files):
                            data = f.getvalue()
                            if ext_of(f.name) != "pdf" or not data.startswith(b"%PDF"):
                                st.error(f"{f.name} is not a valid PDF - skipped.")
                                continue
                            clean = "".join(ch if ch.isascii() and (ch.isalnum() or ch in "._-") else "_"
                                            for ch in f.name)
                            path = f"{school_id}/kjsea/{uuid.uuid4().hex[:8]}_{clean}"
                            if safe(lambda: sb.storage.from_(BUCKET).upload(
                                    path, data, {"content-type": "application/pdf"}),
                                    f"Upload failed for {f.name}") is None:
                                continue
                            rec = safe(lambda: sb.table("kjsea_documents").insert({
                                "school_id": school_id, "category": cat, "grade": grade,
                                "subject_id": str(sub) if sub else None, "term": term, "year": int(year),
                                "title": title.strip() or f.name, "file_path": path, "file_name": f.name,
                                "size_bytes": len(data), "uploaded_by": username}).execute(),
                                "Could not save the record")
                            if rec is None:  # don't leave orphan files in storage
                                safe(lambda: sb.storage.from_(BUCKET).remove([path]), "Cleanup failed")
                            else:
                                ok += 1
                        if ok:
                            st.session_state[f"{kp}_msg"] = f"Uploaded {ok} PDF(s)."
                            st.rerun()

    docs = safe(lambda: sb.table("kjsea_documents").select("*").eq("school_id", school_id)
                .order("uploaded_at", desc=True).execute().data, "Run schema_kjsea.sql first") or []
    by_id = {str(k): v for k, v in sub_name.items()}
    if view is not None:
        docs = [d for d in docs if not d.get("subject_id") or any(
            _rule_ok(view, k, d["grade"]) for k in sub_name if str(k) == d["subject_id"])]
    if not docs:
        st.info("No KJSEA PDFs uploaded yet.")
        return
    f1, f2, f3 = st.columns(3)
    fc = f1.selectbox("Show category", ["All"] + KJSEA_CATEGORIES, key=f"{kp}_fc")
    fg = f2.selectbox("Show grade", ["All"] + grades, key=f"{kp}_fg")
    fs = f3.selectbox("Show subject", ["All"] + list(by_id), key=f"{kp}_fs",
                      format_func=lambda i: by_id.get(i, "All"))
    shown = [d for d in docs if fc in ("All", d["category"]) and fg in ("All", d["grade"])
             and fs in ("All", d.get("subject_id"))]
    st.caption(f"{len(shown)} of {len(docs)} PDF(s)")
    cols = st.columns(2)
    for n, d in enumerate(shown):
        with cols[n % 2]:
            meta = " · ".join([d["category"], by_id.get(d.get("subject_id"), "All subjects"), d["grade"],
                               f"{d['term']} {d['year']}", f"by {d.get('uploaded_by') or '-'}"])
            mine = edit is None or d.get("uploaded_by") == username
            item_card(d, bucket_url(BUCKET, d["file_path"]), meta, key=f"{kp}_{d['id']}",
                      actions=(lambda d=d: _kjsea_delete(d)) if mine else None)


def render_grades(school_id: str, level: str = ""):
    """Grading module: continuous assessment, tests and exams. KNEC projects are separate."""
    students = load("students", school_id)
    subjects = load("subjects", school_id)
    tasks = [t for t in load("assessment_tasks", school_id) if t["task_type"] != "KNEC Project"]

    hero("📝 Grading Hub", "Subjects, class tasks, tests and exams · marks, reports and rankings", "grading")
    names = ["📋 Mark Sheet", "📚 Subjects & Tasks", "✏️ Enter Marks", "🧾 Results", "📊 Reports", "🏆 Rankings"]
    if level == "JSS":
        names.append("📑 KJSEA PDFs")
    tabs = st.tabs(names)
    if level == "JSS":
        with tabs[6]:
            render_kjsea(school_id, subjects, st.session_state.user["username"], kp="kja")
    with tabs[0]:
        _marksheet(school_id, students, subjects, tasks, "Grading", "gr", level=level)
    with tabs[1]:
        _tab_subjects_tasks(school_id, subjects, tasks, level)
    with tabs[2]:
        _tab_marks(school_id, students, subjects, tasks)
    with tabs[3]:
        _tab_results(school_id, students, subjects, tasks)
    with tabs[4]:
        _tab_reports(school_id, students, subjects, tasks, kp="rp")
    with tabs[5]:
        _tab_rankings(school_id, students, subjects, tasks, kp="rk")

    legacy = load("grades", school_id)
    if legacy:
        with st.expander("Older single-score grades (kept for reference)"):
            st.dataframe(pd.DataFrame(legacy), use_container_width=True, hide_index=True)


def render_knec(school_id: str, level: str = ""):
    """KNEC project module: its own design, marks, groups, portfolios and reports."""
    students = load("students", school_id)
    subjects = load("subjects", school_id)
    tasks = load("assessment_tasks", school_id)
    hero("🎯 KNEC Projects", "Project design, group work, portfolios and learner project results", "knec")
    _tab_knec(school_id, level, students, subjects, tasks)


# ----------------------------- Subjects & tasks -----------------------------
def _tab_subjects_tasks(school_id, subjects, tasks, level=""):
    # Every standard learning area for the school's level, so grading covers all subjects.
    lv = "Primary" if (level or "").lower().startswith("prim") else "JSS"
    have = {s["name"].strip().lower() for s in subjects}
    missing = [n for n in KNEC_SUBJECTS[lv] if n.lower() not in have]
    if missing:
        st.info(f"{len(missing)} of the {len(KNEC_SUBJECTS[lv])} {lv} learning areas are not added yet: "
                f"{', '.join(missing)}")
        if st.button(f"➕ Add all {len(missing)} missing subject(s)", type="primary", key="gr_add_std"):
            if safe(lambda: sb.table("subjects").insert(
                    [{"school_id": school_id, "name": n} for n in missing]).execute(),
                    "Could not add subjects") is not None:
                refresh()
                st.rerun()
    sub_name = {s["id"]: s["name"] for s in subjects}
    c1, c2 = st.columns(2)

    with c1:
        st.subheader("Add subject")
        with st.form("add_subject", clear_on_submit=True):
            name = st.text_input("Subject name (e.g. Integrated Science)")
            if st.form_submit_button("Add subject") and name.strip():
                res = safe(lambda: sb.table("subjects").insert(
                    {"school_id": school_id, "name": name.strip()}).execute(),
                    "Could not add subject (it may already exist)")
                if res is not None:
                    refresh()
                    st.rerun()

    with c2:
        st.subheader("Add a task to a subject")
        if not subjects:
            st.info("Add a subject first.")
        else:
            with st.form("add_task", clear_on_submit=True):
                sub = st.selectbox("Subject", list(sub_name), format_func=lambda i: sub_name[i])
                title = st.text_input("Task title (e.g. Water Filter Project)")
                ttype = st.selectbox("Type", TASK_TYPES)
                a, b, c = st.columns(3)
                term = a.selectbox("Term", TERMS)
                year = b.number_input("Year", 2020, 2100, date.today().year)
                max_marks = c.number_input("Out of (max marks)", 1.0, 1000.0, 100.0)
                weight = st.number_input(
                    "Weight", 0.1, 100.0, 1.0,
                    help="How much this task counts in the subject score. "
                         "A task with weight 2 counts twice as much as weight 1.")
                grade = st.text_input("Class / Grade (leave blank for all students)")
                if st.form_submit_button("Add task") and title.strip():
                    res = safe(lambda: sb.table("assessment_tasks").insert({
                        "school_id": school_id, "subject_id": sub, "title": title.strip(),
                        "task_type": ttype, "term": term, "year": int(year),
                        "max_marks": float(max_marks), "weight": float(weight),
                        "grade": grade.strip(),
                    }).execute(), "Could not add task")
                    if res is not None:
                        refresh()
                        st.rerun()

    st.subheader("All tasks")
    if not tasks:
        st.info("No tasks yet. Add as many as you need for each subject.")
        return
    df = pd.DataFrame(tasks)
    df["Subject"] = df["subject_id"].map(sub_name)
    df = df.sort_values(["Subject", "year", "term"])
    st.dataframe(
        df[["Subject", "title", "task_type", "term", "year", "max_marks", "weight", "grade"]]
        .rename(columns={"title": "Task", "task_type": "Type", "term": "Term", "year": "Year",
                         "max_marks": "Out of", "weight": "Weight", "grade": "Class"}),
        use_container_width=True, hide_index=True)

    with st.expander("Delete a task"):
        tmap = {t["id"]: f"{sub_name.get(t['subject_id'], '?')} - {t['title']} ({t['term']} {t['year']})"
                for t in tasks}
        del_id = st.selectbox("Task", list(tmap), format_func=lambda i: tmap[i], key="del_task")
        st.warning("Deleting a task also deletes its marks, groups and portfolio records.")
        if st.checkbox("I understand", key="del_task_ok") and st.button("Delete task"):
            if safe(lambda: sb.table("assessment_tasks").delete().eq("id", del_id).execute(),
                    "Could not delete task") is not None:
                refresh()
                st.rerun()


# ------------------------------- Enter marks --------------------------------
def _tab_marks(school_id, students, subjects, tasks):
    if not tasks:
        st.info("Create a subject and a task first.")
        return
    sub_name = {s["id"]: s["name"] for s in subjects}
    used = [sid for sid in sub_name if any(t["subject_id"] == sid for t in tasks)]
    f1, f2 = st.columns(2)
    sub_id = f1.selectbox("Subject", used, format_func=lambda i: sub_name[i], key="mk_sub")
    sub_tasks = [t for t in tasks if t["subject_id"] == sub_id]
    tmap = {t["id"]: t for t in sub_tasks}
    tid = f2.selectbox(
        "Task", list(tmap), key="mk_task",
        format_func=lambda i: f"{tmap[i]['title']} · {tmap[i]['task_type']} · "
                              f"{tmap[i]['term']} {tmap[i]['year']} (/{tmap[i]['max_marks']:g})")
    task = tmap[tid]
    max_marks = float(task["max_marks"])
    roster = roster_for(students, task)
    if not roster:
        st.info("No students match this task's class.")
        return
    if task["task_type"] == "KNEC Project":
        st.caption("Tip: group marks can be applied to all members in the **KNEC Groups** tab; "
                   "you can still adjust individual marks here.")

    existing = safe(lambda: sb.table("task_scores").select("student_id,marks,remarks")
                    .eq("task_id", tid).execute().data, "Could not load marks") or []
    ex = {e["student_id"]: e for e in existing}
    df = pd.DataFrame({
        "student_id": [s["id"] for s in roster],
        "Student": [s["name"] for s in roster],
        "Marks": [ex.get(s["id"], {}).get("marks") for s in roster],
        "Remarks": [ex.get(s["id"], {}).get("remarks") or "" for s in roster],
    })
    df["Marks"] = pd.to_numeric(df["Marks"])
    edited = st.data_editor(
        df, key=f"marks_{tid}", hide_index=True, use_container_width=True,
        disabled=["student_id", "Student"],
        column_config={
            "student_id": None,
            "Marks": st.column_config.NumberColumn(f"Marks (out of {max_marks:g})",
                                                   min_value=0.0, max_value=max_marks, step=0.5),
        })

    entered = edited["Marks"].dropna()
    m1, m2, m3 = st.columns(3)
    m1.metric("Marked", f"{len(entered)}/{len(edited)}")
    m2.metric("Mean", f"{entered.mean():.1f}" if len(entered) else "-")
    m3.metric("Highest", f"{entered.max():g}" if len(entered) else "-")

    if st.button("💾 Save all marks", type="primary", key=f"save_{tid}"):
        rows, bad = [], []
        for _, r in edited.iterrows():
            if pd.isna(r["Marks"]):
                continue
            if not 0 <= float(r["Marks"]) <= max_marks:
                bad.append(r["Student"])
                continue
            rows.append({
                "school_id": school_id, "task_id": tid, "student_id": r["student_id"],
                "marks": float(r["Marks"]),
                "remarks": str(r["Remarks"]) if pd.notna(r["Remarks"]) else "",
            })
        if bad:
            st.error(f"Marks must be between 0 and {max_marks:g}. Fix: {', '.join(bad)}")
        elif not rows:
            st.warning("No marks entered.")
        else:
            res = safe(lambda: sb.table("task_scores")
                       .upsert(rows, on_conflict="task_id,student_id").execute(),
                       "Could not save marks")
            if res is not None:
                refresh()
                st.success(f"Saved {len(rows)} mark(s).")


# ------------------------------- KNEC groups --------------------------------
def _tab_groups(school_id, students, tasks, subjects):
    proj = [t for t in tasks if t["task_type"] == "KNEC Project"]
    if not proj:
        st.info("Design your project tasks first (**KNEC Project → Design tasks**), then come back to form groups.")
        return
    sub_name = {s["id"]: s["name"] for s in subjects}
    task = pick_project(tasks, subjects, "gr")
    tid = task["id"]
    max_marks = float(task["max_marks"])
    roster = roster_for(students, task)
    s_name = {s["id"]: s["name"] for s in students}

    groups = safe(lambda: sb.table("project_groups").select("*").eq("task_id", tid)
                  .order("created_at").execute().data, "Could not load groups") or []
    members = safe(lambda: sb.table("group_members").select("*").eq("task_id", tid)
                   .execute().data, "Could not load members") or []
    taken = {m["student_id"]: m["group_id"] for m in members}
    free_ids = [s["id"] for s in roster if s["id"] not in taken]

    st.subheader("Create group")
    with st.form("new_group", clear_on_submit=True):
        gname = st.text_input("Group name (e.g. Group A)")
        picks = st.multiselect("Members", free_ids, format_func=lambda i: s_name.get(i, i))
        if st.form_submit_button("Create group") and gname.strip():
            res = safe(lambda: sb.table("project_groups").insert(
                {"school_id": school_id, "task_id": tid, "name": gname.strip()}).execute(),
                "Could not create group (name may already exist)")
            if res is not None:
                gid = res.data[0]["id"]
                if picks:
                    safe(lambda: sb.table("group_members").insert(
                        [{"school_id": school_id, "group_id": gid, "task_id": tid, "student_id": p}
                         for p in picks]).execute(), "Could not add members")
                st.rerun()

    st.subheader(f"Groups ({len(groups)})")
    if not groups:
        st.info("No groups yet for this project.")
    st.caption(f"Students not yet in a group: {len(free_ids)}")

    for g in groups:
        cur = [m["student_id"] for m in members if m["group_id"] == g["id"]]
        gm = g.get("group_marks")
        label = f"👥 {g['name']} - {len(cur)} member(s)"
        if gm is not None:
            label += f" · group mark {float(gm):g}/{max_marks:g}"
        with st.expander(label):
            opts = cur + [i for i in free_ids if i not in cur]
            new = st.multiselect("Members", opts, default=cur, key=f"mem_{g['id']}",
                                 format_func=lambda i: s_name.get(i, i))
            mark = st.number_input(f"Group marks (out of {max_marks:g})", 0.0, max_marks,
                                   float(gm or 0.0), step=0.5, key=f"gm_{g['id']}")
            rem = st.text_input("Group remarks", g.get("group_remarks") or "", key=f"gr_{g['id']}")
            b1, b2, b3 = st.columns(3)

            if b1.button("Save members", key=f"sm_{g['id']}"):
                removed, added = set(cur) - set(new), set(new) - set(cur)
                if removed:
                    safe(lambda: sb.table("group_members").delete().eq("group_id", g["id"])
                         .in_("student_id", list(removed)).execute(), "Could not remove members")
                if added:
                    safe(lambda: sb.table("group_members").insert(
                        [{"school_id": school_id, "group_id": g["id"], "task_id": tid,
                          "student_id": a} for a in added]).execute(), "Could not add members")
                st.rerun()

            if b2.button("Apply mark to all members", key=f"ap_{g['id']}"):
                safe(lambda: sb.table("project_groups").update(
                    {"group_marks": float(mark), "group_remarks": rem}).eq("id", g["id"]).execute(),
                    "Could not save group mark")
                if cur:
                    res = safe(lambda: sb.table("task_scores").upsert(
                        [{"school_id": school_id, "task_id": tid, "student_id": s,
                          "marks": float(mark), "remarks": rem or "Group mark"} for s in cur],
                        on_conflict="task_id,student_id").execute(), "Could not apply marks")
                    if res is not None:
                        refresh()
                        st.success(f"Applied {mark:g} to {len(cur)} member(s).")
                        st.rerun()
                else:
                    st.warning("Save members first - this group has no members.")

            if b3.button("Delete group", key=f"dg_{g['id']}"):
                safe(lambda: sb.table("project_groups").delete().eq("id", g["id"]).execute(),
                     "Could not delete group")
                st.rerun()


# -------------------------------- Portfolios --------------------------------
def _portfolio_actions(it):
    if st.checkbox("Delete this item", key=f"pdc_{it['id']}") and st.button("Confirm delete", key=f"pd_{it['id']}"):
        safe(lambda: sb.storage.from_(BUCKET).remove([it["file_path"]]), "Could not delete file")
        if safe(lambda: sb.table("project_portfolios").delete().eq("id", it["id"]).execute(),
                "Could not delete record") is not None:
            st.rerun()


def _tab_portfolios(school_id, tasks, subjects):
    proj = [t for t in tasks if t["task_type"] == "KNEC Project"]
    if not proj:
        st.info("Design your project tasks first (**KNEC Project → Design tasks**).")
        return
    tid = pick_project(tasks, subjects, "pf")["id"]
    groups = safe(lambda: sb.table("project_groups").select("id,name").eq("task_id", tid)
                  .order("created_at").execute().data, "Could not load groups") or []
    if not groups:
        st.info("Create groups for this project first (KNEC Groups tab).")
        return
    gname = {g["id"]: g["name"] for g in groups}
    msg = st.session_state.pop("pf_msg", None)
    if msg:
        st.success(msg)
    items = safe(lambda: sb.table("project_portfolios").select("*").eq("task_id", tid)
                 .order("uploaded_at", desc=True).execute().data, "Could not load portfolio") or []
    media_strip(items)

    with st.expander("⬆️ Upload to the portfolio", expanded=not items):
        st.caption(LIMITS_TEXT)
        with st.form("upload_portfolio", clear_on_submit=True):
            c1, c2 = st.columns(2)
            gid = c1.selectbox("Group", list(gname), format_func=lambda i: gname[i])
            title = c2.text_input("Portfolio item title (e.g. Design sketch, Final product video)")
            desc = st.text_area("Description / notes", height=70)
            files = st.file_uploader("Photos, videos or documents", accept_multiple_files=True,
                                     type=ALLOWED_EXT, help=LIMITS_TEXT)
            if st.form_submit_button("Upload to portfolio", type="primary"):
                if not files:
                    st.error("Choose at least one file.")
                else:
                    ok = 0
                    for f, _kind in check_files(files):
                        data = f.getvalue()
                        clean = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in f.name)
                        path = f"{school_id}/{tid}/{gid}/{uuid.uuid4().hex[:8]}_{clean}"
                        up = safe(lambda: sb.storage.from_(BUCKET).upload(
                            path, data, {"content-type": f.type or "application/octet-stream"}),
                            f"Upload failed for {f.name}")
                        if up is None:
                            continue
                        rec = safe(lambda: sb.table("project_portfolios").insert({
                            "school_id": school_id, "task_id": tid, "group_id": gid,
                            "title": title.strip() or f.name, "description": desc,
                            "file_path": path, "file_name": f.name,
                            "file_type": f.type or "", "size_bytes": len(data),
                        }).execute(), "Could not save portfolio record")
                        if rec is None:  # don't leave orphan files in storage
                            safe(lambda: sb.storage.from_(BUCKET).remove([path]), "Cleanup failed")
                        else:
                            ok += 1
                    if ok:
                        st.session_state["pf_msg"] = f"Uploaded {ok} file(s) to the portfolio."
                        st.rerun()

    st.subheader("Portfolio by group")
    for g_id, name in gname.items():
        mine = [i for i in items if i["group_id"] == g_id]
        with st.expander(f"📁 {name} · {len(mine)} item(s)", expanded=len(gname) == 1):
            if not mine:
                st.caption("Nothing uploaded yet.")
                continue
            cols = st.columns(2)
            for n, it in enumerate(mine):
                with cols[n % 2]:
                    item_card(it, bucket_url(BUCKET, it["file_path"]), it["uploaded_at"][:10],
                              key=f"pf_{it['id']}", actions=lambda it=it: _portfolio_actions(it))



# ------------------------- Results board & rankings --------------------------
def build_board(students, subjects, tasks, scores, term="All", year="All"):
    """One row per student: subject % (weighted over tasks), Average %, Level, Subjects marked.
    Returns (m, board, subject_columns). m holds the per-task rows used for breakdowns."""
    if not scores or not tasks:
        return None, None, []
    info = {s["id"]: s for s in students}
    sub_name = {s["id"]: s["name"] for s in subjects}
    sc = pd.DataFrame(scores)[["task_id", "student_id", "marks", "remarks"]]
    tk = (pd.DataFrame(tasks)[["id", "subject_id", "title", "task_type", "term", "year",
                               "max_marks", "weight"]].rename(columns={"id": "task_id"}))
    m = sc.merge(tk, on="task_id")
    for c in ("marks", "max_marks", "weight"):
        m[c] = m[c].astype(float)
    if term != "All":
        m = m[m["term"] == term]
    if year != "All":
        m = m[m["year"] == year]
    m = m[m["student_id"].isin(info)]
    if m.empty:
        return m, None, []
    m["pct"] = m["marks"] / m["max_marks"] * 100
    m["pw"] = m["pct"] * m["weight"]
    g = m.groupby(["student_id", "subject_id"]).agg(pw=("pw", "sum"), w=("weight", "sum")).reset_index()
    g["pct"] = (g["pw"] / g["w"]).round(1)
    piv = g.pivot(index="student_id", columns="subject_id", values="pct")
    subj_cols = [sub_name.get(c, str(c)) for c in piv.columns]
    piv.columns = subj_cols
    piv["Average %"] = piv[subj_cols].mean(axis=1).round(1)
    piv["Subjects"] = piv[subj_cols].notna().sum(axis=1).astype(int)
    piv.insert(0, "Stream", [normalize_stream(info[i].get("stream")) for i in piv.index])
    piv.insert(0, "Grade", [normalize_grade(info[i].get("grade")) for i in piv.index])
    piv.insert(0, "Student", [info[i]["name"] for i in piv.index])
    piv["Level"] = [level_for(p, g) for p, g in zip(piv["Average %"], piv["Grade"])]
    return m, piv, subj_cols


def add_positions(df, metric):
    """Adds Stream Pos, Grade Pos, School Pos (as 'n/N') plus numeric _stream_r/_grade_r/_school_r.
    Tied students share a position (1, 2, 2, 4)."""
    d = df.copy()
    for label, key, keys in (("Stream Pos", "_stream_r", ["Grade", "Stream"]),
                             ("Grade Pos", "_grade_r", ["Grade"]),
                             ("School Pos", "_school_r", [])):
        if keys:
            grp = d.groupby(keys)[metric]
            r, n = grp.rank(ascending=False, method="min"), grp.transform("count")
        else:
            r = d[metric].rank(ascending=False, method="min")
            n = pd.Series(d[metric].count(), index=d.index)
        d[key] = r
        d[label] = [f"{int(a)}/{int(b)}" if pd.notna(a) else "" for a, b in zip(r, n)]
    return d


MEDALS = {1: "🥇", 2: "🥈", 3: "🥉"}


def _pos_label(r, text):
    return f"{MEDALS.get(int(r), '')} {text}".strip() if pd.notna(r) else ""


# ------------------------------- School ranking ------------------------------
# Points per subject: EE1=8 ... BE2=1 (8-level scale) or EE=4 ... BE=1 (4-level scale).
def _points(pct, grade) -> int:
    codes = [c for _, c, _ in (LEVELS_8 if is_jss(grade) else LEVELS)]
    return len(codes) - codes.index(level_for(pct, grade))


def _all_rows(make_query) -> list:
    """Supabase returns at most 1000 rows per request, so read in pages."""
    out, start = [], 0
    while True:
        page = make_query().range(start, start + 999).execute().data or []
        out += page
        if len(page) < 1000:
            return out
        start += 1000


def _school_data(sid, kjsea=False):
    students = _all_rows(lambda: sb.table("students").select("*").eq("school_id", sid).order("id"))
    subjects = _all_rows(lambda: sb.table("subjects").select("*").eq("school_id", sid).order("id"))
    tasks = [t for t in _all_rows(lambda: sb.table("assessment_tasks").select("*").eq("school_id", sid).order("id"))
             if (t["task_type"] == "KNEC Project") == kjsea]
    ids, scores = [t["id"] for t in tasks], []
    for i in range(0, len(ids), 100):
        chunk = ids[i:i + 100]
        scores += _all_rows(lambda: sb.table("task_scores").select("task_id,student_id,marks,remarks")
                            .in_("task_id", chunk).order("task_id").order("student_id"))
    return students, subjects, tasks, scores


def school_points(students, subjects, tasks, scores, term, year):
    """-> (learners, mean points, total points), or None when the school has no marks for the period."""
    m, board, _ = build_board(students, subjects, tasks, scores, term, year)
    if board is None:
        return None
    g = m.dropna(subset=["pct"]).groupby(["student_id", "subject_id"])[["pw", "weight"]].sum()
    g = g[g["weight"] > 0]
    if g.empty:
        return None
    grade = board["Grade"].to_dict()
    g["points"] = [_points(round(pw / w, 1), grade[sid])
                   for (sid, _), pw, w in zip(g.index, g["pw"], g["weight"])]
    per_learner = g.groupby(level=0)["points"].mean()
    return len(per_learner), float(per_learner.mean()), int(g["points"].sum())


def render_school_ranking(own_id=None, own_level=None, kp="sr"):
    """own_id=None: owner sees every school. Otherwise a school sees only its own position."""
    st.markdown("##### School ranking by points")
    c1, c2, c3 = st.columns(3)
    level = own_level or c1.selectbox("Level", list(SCHOOL_LEVELS), index=1, key=f"{kp}_lv")
    term = c2.selectbox("Term", ["All"] + TERMS, key=f"{kp}_term")
    year = c3.selectbox("Year", ["All"] + list(range(datetime.now(EAT).year, 2023, -1)), index=1, key=f"{kp}_year")
    kjsea = False
    if level == "JSS":
        kjsea = st.radio("Ranking", ["School assessments", "KJSEA"], horizontal=True,
                         key=f"{kp}_kind") == "KJSEA"
        if kjsea:
            st.caption("KJSEA ranking uses the KNEC project marks entered in this app. It is not an official KNEC result.")
    if not st.button("Calculate ranking", type="primary", key=f"{kp}_go"):
        return
    rows = []
    try:
        schools = sb.table("schools").select("id,name,level,active").eq("level", level).execute().data or []
        for sch in schools:
            if sch.get("active") is False and sch["id"] != own_id:
                continue
            res = school_points(*_school_data(sch["id"], kjsea), term, year)
            if res:
                rows.append({"id": sch["id"], "School": sch["name"], "Learners": res[0],
                             "Mean points": round(res[1], 3), "Total points": res[2]})
    except Exception as e:  # noqa: BLE001 - a partial ranking would be wrong, so show none
        st.error(f"Could not calculate the ranking: {e}")
        return
    if not rows:
        st.info("No marks have been entered for this period.")
        return
    df = pd.DataFrame(rows).sort_values(["Mean points", "School"], ascending=[False, True])
    df.insert(0, "Position", df["Mean points"].rank(ascending=False, method="min").astype(int))
    if own_id is None:
        st.dataframe(df.drop(columns="id"), use_container_width=True, hide_index=True)
        st.download_button("Download ranking (CSV)", df.drop(columns="id").to_csv(index=False),
                           f"{'kjsea' if kjsea else 'school'}_ranking_{level}.csv", "text/csv", key=f"{kp}_dl")
    else:
        mine = df[df["id"] == own_id]
        if mine.empty:
            st.info("Your school has no marks for this period yet.")
        else:
            r = mine.iloc[0]
            a, b, c = st.columns(3)
            a.metric("Position", f"{r['Position']} of {len(df)}")
            b.metric("Mean points", f"{r['Mean points']:.3f}")
            c.metric("Total points", int(r["Total points"]))


# ---------------------------------- Reports ---------------------------------
def _tab_reports(school_id, students, subjects, tasks, kp="rp"):
    scores = load("task_scores", school_id)
    if not scores or not tasks:
        st.info("Marks will appear here once you save some.")
        return
    all_m, _, _ = build_board(students, subjects, tasks, scores)
    if all_m is None or all_m.empty:
        st.info("Marks will appear here once you save some.")
        return
    f1, f2, f3, f4 = st.columns(4)
    term = f1.selectbox("Term", ["All"] + TERMS, key=f"{kp}_term")
    year = f2.selectbox("Year", ["All"] + sorted(all_m["year"].unique().tolist(), reverse=True), key=f"{kp}_year")
    m, board, subj_cols = build_board(students, subjects, tasks, scores, term, year)
    if board is None:
        st.info("No marks match these filters.")
        return

    grades = sorted({g for g in board["Grade"] if g}, key=grade_sort_key)
    grade = f3.selectbox("Grade", ["All"] + grades, key=f"{kp}_grade")
    streams = sorted({s for s in (board[board["Grade"] == grade]["Stream"] if grade != "All" else board["Stream"]) if s})
    stream = f4.selectbox("Stream", ["All"] + streams, key=f"{kp}_stream")

    ranked = add_positions(board, "Average %")           # positions use the whole school's results
    view = ranked
    if grade != "All":
        view = view[view["Grade"] == grade]
    if stream != "All":
        view = view[view["Stream"] == stream]
    if view.empty:
        st.info("No marks for this class yet.")
        return
    view = view.sort_values(["_school_r", "Student"])

    st.subheader("Class summary (subject scores in %)")
    show = ["Student", "Grade", "Stream"] + subj_cols + ["Average %", "Level", "Stream Pos", "Grade Pos"]
    st.dataframe(view[show], use_container_width=True, hide_index=True)
    st.caption(level_legend())
    st.download_button("⬇️ Download CSV", view[show].to_csv(index=False).encode(), "class_summary.csv", "text/csv")

    st.subheader("Student breakdown")
    sid = st.selectbox("Student", view.index.tolist(), format_func=lambda i: view.loc[i, "Student"], key=f"{kp}_stu")
    row = view.loc[sid]
    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Average", f"{row['Average %']:g}%")
    k2.metric("Level", row["Level"])
    k3.metric("Stream position", row["Stream Pos"] or "-")
    k4.metric("Grade position", row["Grade Pos"] or "-")
    sub_name = {s["id"]: s["name"] for s in subjects}
    d = m[m["student_id"] == sid].copy()
    d["Subject"] = d["subject_id"].map(sub_name)
    d["Level"] = [level_for(p, row["Grade"]) for p in d["pct"]]
    d["pct"] = d["pct"].round(1)
    st.dataframe(
        d[["Subject", "title", "task_type", "term", "year", "marks", "max_marks", "pct", "Level", "remarks"]]
        .rename(columns={"title": "Task", "task_type": "Type", "term": "Term", "year": "Year",
                         "marks": "Marks", "max_marks": "Out of", "pct": "%", "remarks": "Remarks"})
        .sort_values(["Subject", "Year", "Term"]),
        use_container_width=True, hide_index=True)


# --------------------------------- Rankings ---------------------------------
def _tab_rankings(school_id, students, subjects, tasks, kp="rk"):
    scores = load("task_scores", school_id)
    all_m, _, _ = build_board(students, subjects, tasks, scores)
    if all_m is None or all_m.empty:
        st.info("Rankings appear once marks are saved.")
        return

    f1, f2, f3 = st.columns(3)
    term = f1.selectbox("Term", ["All"] + TERMS, key=f"{kp}_term")
    year = f2.selectbox("Year", ["All"] + sorted(all_m["year"].unique().tolist(), reverse=True), key=f"{kp}_year")
    m, board, subj_cols = build_board(students, subjects, tasks, scores, term, year)
    if board is None:
        st.info("No marks match these filters.")
        return
    rank_by = f3.selectbox("Rank by", ["Overall average"] + subj_cols, key=f"{kp}_by")
    metric = "Average %" if rank_by == "Overall average" else rank_by

    g1, g2, g3 = st.columns(3)
    scope = g1.selectbox("Scope", ["Stream (one class)", "Grade (all streams)", "Whole school"], key=f"{kp}_scope")
    grades = sorted({g for g in board["Grade"] if g}, key=grade_sort_key)
    grade = stream = None
    if scope != "Whole school":
        if not grades:
            st.info("Students need a grade before they can be ranked by class.")
            return
        grade = g2.selectbox("Grade", grades, key=f"{kp}_grade")
    if scope.startswith("Stream"):
        opts = sorted({s for s in board[board["Grade"] == grade]["Stream"]})
        stream = g3.selectbox("Stream", opts, key=f"{kp}_stream",
                              format_func=lambda s: s or "(no stream)")

    strict = False
    if metric == "Average %":
        strict = st.checkbox(f"Fair ranking - only students marked in all {len(subj_cols)} subjects", False,
                             help="Without this, a student marked in only one subject is ranked on that subject alone.")
    base = board.copy()
    if strict:
        base = base[base["Subjects"] == len(subj_cols)]
    base = base.dropna(subset=[metric])
    if base.empty:
        st.info("Nobody has marks for this selection yet.")
        return
    ranked = add_positions(base, metric)

    view, rcol, pcol = ranked, "_school_r", "School Pos"
    if scope.startswith("Stream"):
        view = ranked[(ranked["Grade"] == grade) & (ranked["Stream"] == stream)]
        rcol, pcol = "_stream_r", "Stream Pos"
    elif scope.startswith("Grade"):
        view = ranked[ranked["Grade"] == grade]
        rcol, pcol = "_grade_r", "Grade Pos"
    if view.empty:
        st.info("No ranked students in this class yet.")
        return
    view = view.sort_values([rcol, "Student"])

    # podium
    top = view.head(3)
    pods = "".join(
        f'<div class="pod p{int(r[rcol])}"><div class="medal">{MEDALS.get(int(r[rcol]), "")}</div>'
        f'<div class="pod-name">{html.escape(r["Student"])}</div>'
        f'<div class="pod-class">{html.escape(class_label(r["Grade"], r["Stream"]))}</div>'
        f'<div class="pod-score">{r[metric]:g}%</div></div>'
        for _, r in top.iterrows() if int(r[rcol]) <= 3)
    st.markdown(f'<div class="podium">{pods}</div>', unsafe_allow_html=True)

    s1, s2, s3, s4 = st.columns(4)
    s1.metric("Students ranked", len(view))
    s2.metric("Mean", f"{view[metric].mean():.1f}%")
    s3.metric("Highest", f"{view[metric].max():g}%")
    s4.metric("Lowest", f"{view[metric].min():g}%")

    table = view.copy()
    table["Position"] = [_pos_label(r, p) for r, p in zip(table[rcol], table[pcol])]
    cols = ["Position", "Student", "Grade", "Stream"] + subj_cols + ["Average %", "Level"]
    extra = [c for c in ("Stream Pos", "Grade Pos") if c != pcol]
    st.dataframe(table[cols + extra], use_container_width=True, hide_index=True)
    st.download_button("⬇️ Download ranking (CSV)", table[cols + extra].to_csv(index=False).encode(),
                       "ranking.csv", "text/csv")

    # stream league table
    lg = ranked if scope == "Whole school" else ranked[ranked["Grade"] == grade]
    league = (lg.groupby(["Grade", "Stream"])[metric].agg(["mean", "count"]).reset_index()
              .sort_values("mean", ascending=False))
    if len(league) > 1:
        st.subheader("Class league table")
        league["Position"] = range(1, len(league) + 1)
        league["Class"] = [class_label(g, s) for g, s in zip(league["Grade"], league["Stream"])]
        league["Mean %"] = league["mean"].round(1)
        league["Students"] = league["count"]
        st.dataframe(league[["Position", "Class", "Mean %", "Students"]],
                     use_container_width=True, hide_index=True)


# ------------------------------- KNEC project --------------------------------
# Standard CBC learning areas. Edit the names if your school uses different ones.
KNEC_SUBJECTS = {
    "Primary": ["English", "Kiswahili", "Mathematics", "Science and Technology", "Social Studies",
                "Agriculture and Nutrition", "Religious Education", "Creative Arts"],            # 8
    "JSS": ["English", "Kiswahili", "Mathematics", "Integrated Science", "Social Studies",
            "Pre-Technical Studies", "Agriculture and Nutrition", "Religious Education",
            "Creative Arts and Sports"],                                                         # 9
}
LEVEL_GRADES = {"Primary": [f"Grade {n}" for n in range(1, 7)],
                "JSS": [f"Grade {n}" for n in range(7, 10)]}


def task_no(t) -> int:
    """'Task 3' -> 3 (0 for tasks that were named by hand)."""
    m = re.fullmatch(r"Task (\d+)", (t.get("title") or "").strip())
    return int(m.group(1)) if m else 0


def pick_project(tasks, subjects, key):
    """Subject + project-task selectors used by the Groups and Portfolios tabs."""
    proj = [t for t in tasks if t["task_type"] == "KNEC Project"]
    sub_name = {s["id"]: s["name"] for s in subjects}
    used = [sid for sid in sub_name if any(t["subject_id"] == sid for t in proj)]
    c1, c2 = st.columns([1, 2])
    sid = c1.selectbox("Subject", used, key=f"{key}_sub", format_func=lambda i: sub_name[i])
    opts = sorted([t for t in proj if t["subject_id"] == sid],
                  key=lambda t: (-t["year"], t["term"], t.get("grade") or "", task_no(t) or 99, t["title"]))
    pmap = {t["id"]: t for t in opts}
    tid = c2.selectbox(
        "Project task", list(pmap), key=f"{key}_task",
        format_func=lambda i: f"{pmap[i]['title']} · {pmap[i].get('grade') or 'All grades'} · "
                              f"{pmap[i]['term']} {pmap[i]['year']} (/{float(pmap[i]['max_marks']):g})")
    return pmap[tid]


def knec_results(edited, sub_tasks, labels, grade=None):
    """Totals, percentage, level and class position for the marks grid (percent uses only tasks marked)."""
    cols = [labels[t["id"]] for t in sub_tasks]
    vals = edited[cols].apply(pd.to_numeric, errors="coerce")
    mx = pd.Series({labels[t["id"]]: float(t["max_marks"]) for t in sub_tasks})
    done = vals.notna().astype(float)
    total = vals.sum(axis=1)
    out_of = done.mul(mx, axis=1).sum(axis=1)
    pct = (total / out_of * 100).where(out_of > 0).round(1)
    pos = pct.rank(ascending=False, method="min")
    n = int(pct.notna().sum())
    res = pd.DataFrame({
        "Position": [_pos_label(p, f"{int(p)}/{n}") if pd.notna(p) else "" for p in pos],
        "Student": edited["Student"], "Stream": edited["Stream"],
        "Total": [f"{t:g}/{o:g}" if o > 0 else "" for t, o in zip(total, out_of)],
        "%": pct, "Level": [level_for(p, grade) for p in pct], "_p": pos,
    })
    res = res.sort_values(["_p", "Student"]).drop(columns="_p")
    return res, pct


def _tab_knec(school_id, level, students, subjects, tasks):
    default = 0 if (level or "").lower().startswith("prim") else 1
    kopts = [level] if level in ("Primary", "JSS") else ["Primary", "JSS"]
    lv = st.radio("Level", kopts, index=0 if len(kopts) == 1 else default, horizontal=True, key="knec_level",
                  format_func=lambda x: f"{x} ({len(KNEC_SUBJECTS[x])} subjects)")
    knec = [t for t in tasks if t["task_type"] == "KNEC Project"]
    t1, t2, t3, t4, t5, t6 = st.tabs(["🧩 Design tasks", "✏️ Enter marks", "👥 Groups", "📁 Portfolios",
                                      "📋 Class summary", "🏆 Rankings"])
    with t1:
        _knec_design(school_id, lv, subjects, knec)
    with t2:
        _marksheet(school_id, students, subjects, tasks, "KNEC Project", "kn", level=level)
        with st.expander("Classic view: one grid per subject (task columns)"):
            _knec_marks(school_id, students, subjects, knec)
    with t3:
        _tab_groups(school_id, students, knec, subjects)
    with t4:
        _tab_portfolios(school_id, knec, subjects)
    with t5:
        _tab_reports(school_id, students, subjects, knec, kp="kc")
    with t6:
        _tab_rankings(school_id, students, subjects, knec, kp="kr")


# ------------------------------- Design tasks --------------------------------
def _knec_design(school_id, lv, subjects, knec):
    msg = st.session_state.pop("knec_msg", None)
    if msg:
        st.success(msg)
    std = KNEC_SUBJECTS[lv]
    std_l = {n.lower() for n in std}
    have = {s["name"].strip().lower(): s for s in subjects}
    missing = [n for n in std if n.lower() not in have]
    if missing:
        st.info(f"{len(missing)} of the {len(std)} standard {lv} subjects are not added yet: "
                f"{', '.join(missing)}")
        if st.button(f"➕ Add the {len(missing)} missing subject(s)", key="knec_add_std"):
            if safe(lambda: sb.table("subjects").insert(
                    [{"school_id": school_id, "name": n} for n in missing]).execute(),
                    "Could not add subjects") is not None:
                refresh()
                st.rerun()
    ordered = ([have[n.lower()] for n in std if n.lower() in have]
               + [s for s in subjects if s["name"].strip().lower() not in std_l])
    if not ordered:
        return

    c1, c2, c3, c4 = st.columns(4)
    grade = c1.selectbox("Grade", LEVEL_GRADES[lv], key="kd_grade")
    term = c2.selectbox("Term", TERMS, key="kd_term")
    year = int(c3.number_input("Year", 2020, 2100, date.today().year, key="kd_year"))

    def ex_map_for(g):
        return {(t["subject_id"], task_no(t)): t for t in knec
                if (t.get("grade") or "") == g and t["term"] == term and t["year"] == year and task_no(t) > 0}

    ex = ex_map_for(grade)
    have_n = max([k[1] for k in ex], default=0)
    n = int(c4.number_input("Number of tasks", 1, 20, max(have_n, 4), key=f"kd_n_{grade}_{term}_{year}"))

    st.caption("Type the **out of** (max marks) for each task. Leave a cell empty if that subject has no such task. "
               "You can copy a cell and paste it down a column.")
    data = {"subject_id": [s["id"] for s in ordered], "Subject": [s["name"] for s in ordered]}
    for i in range(1, n + 1):
        data[f"Task {i}"] = pd.to_numeric(pd.Series(
            [float(ex[(s["id"], i)]["max_marks"]) if (s["id"], i) in ex else None for s in ordered]),
            errors="coerce")
    cfg = {"subject_id": None}
    for i in range(1, n + 1):
        cfg[f"Task {i}"] = st.column_config.NumberColumn(
            f"Task {i}", min_value=1.0, max_value=1000.0, step=1.0, format="%g",
            help="Out of (max marks). Leave blank if this subject has no such task.")
    edited = st.data_editor(
        pd.DataFrame(data), key=f"kd_edit_{lv}_{grade}_{term}_{year}_{n}_{len(ordered)}", hide_index=True,
        use_container_width=True, disabled=["subject_id", "Subject"], column_config=cfg)

    tcols = [f"Task {i}" for i in range(1, n + 1)]
    tot = pd.DataFrame({"Subject": edited["Subject"], "Tasks": edited[tcols].notna().sum(axis=1),
                        "Project total (out of)": edited[tcols].sum(axis=1)})
    with st.expander("Project total for each subject"):
        st.dataframe(tot, use_container_width=True, hide_index=True)

    others = [g for g in LEVEL_GRADES[lv] if g != grade]
    apply_to = st.multiselect("Also apply this design to", others, key=f"kd_apply_{lv}_{grade}",
                              help="Copies the same tasks and 'out of' marks to the other grades.")

    def diff(ex_map, tgt):
        ins, upd, dele = [], [], []
        for _, r in edited.iterrows():
            for i in range(1, n + 1):
                v, cur = r[f"Task {i}"], ex_map.get((r["subject_id"], i))
                if pd.notna(v):
                    v = float(v)
                    if cur is None:
                        ins.append({"school_id": school_id, "subject_id": r["subject_id"], "title": f"Task {i}",
                                    "task_type": "KNEC Project", "term": term, "year": year, "grade": tgt,
                                    "max_marks": v, "weight": v})
                    elif float(cur["max_marks"]) != v:
                        upd.append((cur, v))
                elif cur is not None:
                    dele.append(cur)
        return ins, upd, dele

    plans = {g: diff(ex if g == grade else ex_map_for(g), g) for g in [grade] + apply_to}
    n_ins = sum(len(p[0]) for p in plans.values())
    n_upd = sum(len(p[1]) for p in plans.values())
    n_del = sum(len(p[2]) for p in plans.values())
    st.write(f"Pending: **{n_ins}** new, **{n_upd}** changed, **{n_del}** removed.")
    ok_del = True
    if n_del:
        ok_del = st.checkbox(f"I understand {n_del} task(s) and any marks entered for them will be deleted",
                             key="kd_confirm")

    if st.button("💾 Save task design", type="primary", disabled=not (n_ins or n_upd or n_del) or not ok_del):
        # never let a lower 'out of' hide marks that were already entered
        changed = {c["id"]: (c, v) for p in plans.values() for c, v in p[1]}
        if changed:
            sc = safe(lambda: sb.table("task_scores").select("task_id,marks")
                      .in_("task_id", list(changed)).execute().data, "Could not check existing marks") or []
            over = sorted({f"{c['title']} ({c.get('grade')})" for r in sc
                           for c, v in [changed[r["task_id"]]] if float(r["marks"]) > v})
            if over:
                st.error("Some students already have marks above the new 'out of' for: " + ", ".join(over)
                         + ". Correct those marks first.")
                return
        good = True
        for ins, upd, dele in plans.values():
            if ins:
                good &= safe(lambda: sb.table("assessment_tasks").insert(ins).execute(),
                             "Could not add tasks") is not None
            for cur, v in upd:
                good &= safe(lambda: sb.table("assessment_tasks").update({"max_marks": v, "weight": v})
                             .eq("id", cur["id"]).execute(), "Could not update a task") is not None
            if dele:
                good &= safe(lambda: sb.table("assessment_tasks").delete()
                             .in_("id", [c["id"] for c in dele]).execute(),
                             "Could not remove tasks") is not None
        refresh()
        if good:
            st.session_state["knec_msg"] = f"Saved: {n_ins} added, {n_upd} changed, {n_del} removed."
            st.rerun()

    with st.expander("🗑️ Remove a subject"):
        sub_map = {s["id"]: s["name"] for s in ordered}
        gone = st.selectbox("Subject", list(sub_map), format_func=lambda i: sub_map[i], key="kd_rm_sub")
        st.warning("This also deletes all of its tasks and marks.")
        if st.checkbox("I understand", key="kd_rm_ok") and st.button("Remove subject", key="kd_rm_btn"):
            if safe(lambda: sb.table("subjects").delete().eq("id", gone).execute(),
                    "Could not remove subject") is not None:
                refresh()
                st.rerun()


# -------------------------------- Enter marks --------------------------------
def _knec_marks(school_id, students, subjects, knec):
    if not knec:
        st.info("Design the tasks first (Design tasks tab).")
        return
    sub_name = {s["id"]: s["name"] for s in subjects}
    f1, f2, f3, f4, f5 = st.columns(5)
    term = f1.selectbox("Term", TERMS, key="km_term")
    year = f2.selectbox("Year", sorted({t["year"] for t in knec}, reverse=True), key="km_year")
    pool = [t for t in knec if t["term"] == term and t["year"] == year]
    grades = sorted({t.get("grade") or "" for t in pool}, key=grade_sort_key)
    if not grades:
        st.info("No project tasks for this term and year yet.")
        return
    grade = f3.selectbox("Grade", grades, key="km_grade", format_func=lambda g: g or "All grades")
    pool = [t for t in pool if (t.get("grade") or "") == grade]
    subs = [sid for sid in sub_name if any(t["subject_id"] == sid for t in pool)]
    sub = f4.selectbox("Subject", subs, key="km_sub", format_func=lambda i: sub_name[i])
    roster_all = [s for s in students if not grade or normalize_grade(s.get("grade")) == grade]
    streams = sorted({normalize_stream(s.get("stream")) for s in roster_all if normalize_stream(s.get("stream"))})
    stream = f5.selectbox("Stream", ["All streams"] + streams, key="km_stream")
    roster = [s for s in roster_all if stream == "All streams" or normalize_stream(s.get("stream")) == stream]
    roster.sort(key=lambda s: (normalize_stream(s.get("stream")), s["name"]))
    sub_tasks = sorted([t for t in pool if t["subject_id"] == sub],
                       key=lambda t: (task_no(t) or 99, t["title"]))
    if not roster:
        st.info("No students in this class yet.")
        return

    labels = {t["id"]: f"{t['title']} (/{float(t['max_marks']):g})" for t in sub_tasks}
    tids = [t["id"] for t in sub_tasks]
    st.markdown(f"**{sub_name[sub]}** · project total out of **{sum(float(t['max_marks']) for t in sub_tasks):g}**")
    rows = safe(lambda: sb.table("task_scores").select("task_id,student_id,marks")
                .in_("task_id", tids).execute().data, "Could not load marks") or []
    old = {(r["task_id"], r["student_id"]): float(r["marks"]) for r in rows}

    df = pd.DataFrame({"student_id": [s["id"] for s in roster], "Student": [s["name"] for s in roster],
                       "Stream": [normalize_stream(s.get("stream")) for s in roster]})
    cfg = {"student_id": None}
    for t in sub_tasks:
        lbl = labels[t["id"]]
        df[lbl] = pd.to_numeric(pd.Series([old.get((t["id"], s["id"])) for s in roster]), errors="coerce")
        cfg[lbl] = st.column_config.NumberColumn(lbl, min_value=0.0, max_value=float(t["max_marks"]), step=0.5,
                                                 format="%g")
    edited = st.data_editor(
        df, key=f"km_edit_{sub}_{grade}_{term}_{year}_{stream}", hide_index=True, use_container_width=True,
        disabled=["student_id", "Student", "Stream"], column_config=cfg)

    res, pct = knec_results(edited, sub_tasks, labels, grade)
    m1, m2, m3 = st.columns(3)
    m1.metric("Students marked", f"{int(pct.notna().sum())}/{len(edited)}")
    m2.metric("Class mean", f"{pct.mean():.1f}%" if pct.notna().any() else "-")
    m3.metric("Highest", f"{pct.max():g}%" if pct.notna().any() else "-")

    if st.button("💾 Save marks", type="primary", key=f"km_save_{sub}_{grade}_{term}_{year}_{stream}"):
        upserts, deletes, bad = [], {}, []
        for _, r in edited.iterrows():
            for t in sub_tasks:
                v, k, top = r[labels[t["id"]]], (t["id"], r["student_id"]), float(t["max_marks"])
                if pd.notna(v):
                    v = float(v)
                    if not 0 <= v <= top:
                        bad.append(f"{r['Student']} - {t['title']}")
                    elif old.get(k) != v:
                        upserts.append({"school_id": school_id, "task_id": t["id"],
                                        "student_id": r["student_id"], "marks": v, "remarks": ""})
                elif k in old:
                    deletes.setdefault(t["id"], []).append(r["student_id"])
        if bad:
            st.error("Marks must be between 0 and the task's 'out of'. Fix: " + ", ".join(bad[:10]))
        elif not upserts and not deletes:
            st.info("Nothing changed.")
        else:
            good = True
            if upserts:
                good &= safe(lambda: sb.table("task_scores").upsert(
                    upserts, on_conflict="task_id,student_id").execute(), "Could not save marks") is not None
            for tid, sids in deletes.items():
                good &= safe(lambda: sb.table("task_scores").delete().eq("task_id", tid)
                             .in_("student_id", sids).execute(), "Could not clear marks") is not None
            refresh()
            if good:
                st.success(f"Saved {len(upserts)} mark(s), cleared {sum(len(v) for v in deletes.values())}.")

    st.markdown("##### Results preview (updates as you type)")
    st.dataframe(res, use_container_width=True, hide_index=True)
    st.caption("Percent uses only the tasks that have been marked. Levels: " + level_legend())


# ------------------------- Subject mark sheet (teachers) ---------------------
# One sheet per subject: the first row is "OUT OF" (the maximum marks for each task),
# the learners follow underneath in class order and the teacher types each mark in line.
# The same sheet can be downloaded as Excel, filled offline by the subject teacher and
# uploaded back, so every teacher only ever works on their own subject.
MS_MAX_ROW = "▶ OUT OF (max marks)"


def _ms_norm(s) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip().lower()


def df_download(df, sheet: str, base: str):
    """-> (file_name, bytes, mime). Excel when openpyxl is installed, otherwise CSV, so the page never crashes."""
    try:
        import openpyxl  # noqa: F401
        buf = io.BytesIO()
        df.to_excel(buf, index=False, sheet_name=sheet)
        return f"{base}.xlsx", buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    except ImportError:
        return f"{base}.csv", df.to_csv(index=False).encode("utf-8-sig"), "text/csv"


def _ms_template(title: str, cols: list, maxes: dict, roster: list):
    """-> (bytes, extension, mime). Falls back to CSV when openpyxl is not installed."""
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill
    except ImportError:
        rows = [[title], [], ["Student", "Stream"] + cols, [MS_MAX_ROW, ""] + [maxes.get(c) for c in cols]]
        rows += [[x["name"], normalize_stream(x.get("stream")) or ""] + [None] * len(cols) for x in roster]
        return pd.DataFrame(rows).to_csv(index=False, header=False).encode("utf-8-sig"), "csv", "text/csv"
    wb = Workbook()
    ws = wb.active
    ws.title = "Mark sheet"
    ws["A1"] = title
    ws["A1"].font = Font(bold=True, size=13)
    ws["A2"] = "Type the OUT OF for each task in the shaded row, then each learner's mark underneath. Leave blank if not marked."
    ws.append([])
    ws.append(["Student", "Stream"] + cols)                       # row 4 = header
    ws.append([MS_MAX_ROW, ""] + [maxes.get(c) for c in cols])    # row 5 = out of
    for s in roster:
        ws.append([s["name"], normalize_stream(s.get("stream")) or ""] + [None] * len(cols))
    head, top = PatternFill("solid", fgColor="1E3A5F"), PatternFill("solid", fgColor="FFF3C4")
    for c in ws[4]:
        c.font, c.fill, c.alignment = Font(bold=True, color="FFFFFF"), head, Alignment(horizontal="center")
    for c in ws[5]:
        c.font, c.fill, c.alignment = Font(bold=True), top, Alignment(horizontal="center")
    ws.column_dimensions["A"].width = 32
    ws.freeze_panes = "C6"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue(), "xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _ms_read_upload(f, cols: list, roster: list):
    """Excel/CSV -> frame shaped like the sheet (max row first). Returns (frame, problems)."""
    raw = (pd.read_csv(f, header=None, dtype=object) if f.name.lower().endswith(".csv")
           else pd.read_excel(f, header=None, dtype=object))
    hdr = next((i for i in range(min(len(raw), 15)) if _ms_norm(raw.iat[i, 0]) == "student"), None)
    if hdr is None:
        return None, ["Could not find the 'Student' header row. Use the template downloaded from this page."]
    names = {_ms_norm(v): j for j, v in enumerate(raw.iloc[hdr]) if pd.notna(v)}
    use = [c for c in cols if _ms_norm(c) in names]
    if not use:
        return None, [f"None of the task columns ({', '.join(cols[:3])}...) were found in the file."]
    body = raw.iloc[hdr + 1:].reset_index(drop=True)
    if body.empty or "out of" not in _ms_norm(body.iat[0, 0]):
        return None, ["The row under the header must be the 'OUT OF' row."]
    num = lambda v: pd.to_numeric(v, errors="coerce")
    rows, problems = [{"student_id": "__max__", "Student": MS_MAX_ROW, "Stream": "",
                       **{c: num(body.iat[0, names[_ms_norm(c)]]) if c in use else None for c in cols}}], []
    by_key = {(_ms_norm(s["name"]), _ms_norm(normalize_stream(s.get("stream")))): s for s in roster}
    by_name = {}
    for s in roster:
        by_name.setdefault(_ms_norm(s["name"]), []).append(s)
    seen = set()
    for i in range(1, len(body)):
        nm = body.iat[i, 0]
        if pd.isna(nm) or not str(nm).strip():
            continue
        stream = body.iat[i, names["stream"]] if "stream" in names else ""
        s = by_key.get((_ms_norm(nm), _ms_norm(stream if pd.notna(stream) else "")))
        if s is None and len(by_name.get(_ms_norm(nm), [])) == 1:
            s = by_name[_ms_norm(nm)][0]
        if s is None:
            problems.append(f"'{nm}' is not in this class - skipped")
            continue
        if s["id"] in seen:
            problems.append(f"'{nm}' appears twice - second entry skipped")
            continue
        seen.add(s["id"])
        rows.append({"student_id": s["id"], "Student": s["name"], "Stream": normalize_stream(s.get("stream")),
                     **{c: num(body.iat[i, names[_ms_norm(c)]]) if c in use else None for c in cols}})
    return pd.DataFrame(rows), problems


def _ms_save(school_id, ctx, frame, old, tmap, remove_ok):
    """Validate the whole sheet, create/update the tasks from the OUT OF row, then save marks."""
    cols, prefix = ctx["cols"], ctx["prefix"]
    mx, body = frame.iloc[0], frame.iloc[1:]
    errs, maxes = [], {}
    for c in cols:
        v = pd.to_numeric(mx[c], errors="coerce")
        if pd.notna(v) and float(v) <= 0:
            errs.append(f"{c}: OUT OF must be above 0")
        elif pd.notna(v):
            maxes[c] = float(v)
    for c in cols:
        col = pd.to_numeric(body[c], errors="coerce")
        if c not in maxes:
            if col.notna().any():
                errs.append(f"{c}: type its OUT OF in the top row before entering marks")
            continue
        for nm, v in zip(body["Student"], col):
            if pd.notna(v) and not 0 <= float(v) <= maxes[c]:
                errs.append(f"{nm} - {c} must be between 0 and {maxes[c]:g}")
        cur = tmap.get(c)
        if cur is not None and float(cur["max_marks"]) != maxes[c]:
            hi = [k[1] for k, m in old.items() if k[0] == cur["id"] and m > maxes[c]]
            if hi:
                errs.append(f"{c}: {len(hi)} saved mark(s) are above the new OUT OF {maxes[c]:g}")
    drop = [tmap[c] for c in cols if c in tmap and c not in maxes]
    if drop and not remove_ok:
        errs.append("Tick the box to confirm removing the task(s) whose OUT OF you cleared: "
                    + ", ".join(t["title"] for t in drop))
    if errs:
        st.error("Not saved - please fix:\n\n" + "\n".join(f"- {e}" for e in errs[:12]))
        return False
    good, tid_of = True, {c: tmap[c]["id"] for c in tmap}
    new = [{"school_id": school_id, "subject_id": ctx["sub"], "title": c, "task_type": ctx["ttype"],
            "term": ctx["term"], "year": ctx["year"], "grade": ctx["grade"], "max_marks": v, "weight": v}
           for c, v in maxes.items() if c not in tmap]
    if new:
        res = safe(lambda: sb.table("assessment_tasks").insert(new).execute(), "Could not create the tasks")
        if res is None:
            return False
        tid_of.update({r["title"]: r["id"] for r in res.data})
    for c, v in maxes.items():
        if c in tmap and float(tmap[c]["max_marks"]) != v:
            good &= safe(lambda: sb.table("assessment_tasks").update({"max_marks": v, "weight": v})
                         .eq("id", tmap[c]["id"]).execute(), f"Could not update {c}") is not None
    if drop:
        good &= safe(lambda: sb.table("assessment_tasks").delete().in_("id", [t["id"] for t in drop]).execute(),
                     "Could not remove tasks") is not None
    ups, dels = [], {}
    for _, r in body.iterrows():
        for c in maxes:
            v, k = pd.to_numeric(r[c], errors="coerce"), (tid_of[c], r["student_id"])
            if pd.notna(v):
                if old.get(k) != float(v):
                    ups.append({"school_id": school_id, "task_id": tid_of[c], "student_id": r["student_id"],
                                "marks": float(v), "remarks": ""})
            elif k in old:
                dels.setdefault(tid_of[c], []).append(r["student_id"])
    if ups:
        good &= safe(lambda: sb.table("task_scores").upsert(ups, on_conflict="task_id,student_id").execute(),
                     "Could not save marks") is not None
    for tid, sids in dels.items():
        good &= safe(lambda: sb.table("task_scores").delete().eq("task_id", tid).in_("student_id", sids)
                     .execute(), "Could not clear marks") is not None
    refresh()
    if good:
        st.session_state[ctx["msg"]] = (f"Saved: {len(new)} task(s) created, {len(ups)} mark(s) saved, "
                                        f"{sum(len(v) for v in dels.values())} cleared, {len(drop)} task(s) removed.")
    return good


def _covers(rules, sub, grade, stream) -> bool:
    """Do these rules cover this exact sheet? 'All streams' needs a rule that spans every stream."""
    if rules is None:
        return True
    return _rule_full(rules, sub, grade) if stream == "All streams" else _rule_ok(rules, sub, grade, stream)


def _lock_key(ctx, stream) -> dict:
    return {"subject_id": ctx["sub"], "grade": ctx["grade"], "term": ctx["term"], "year": ctx["year"],
            "task_type": ctx["ttype"], "stream": "" if stream == "All streams" else stream}


@fragment
def _marksheet(school_id, students, subjects, tasks, kind, kp, rules=None, level="", edit_rules=None, amend_rules=None):
    """kind = 'KNEC Project' or 'Grading' (class tasks, tests, exams, assignments)."""
    knec = kind == "KNEC Project"
    sub_name = {s["id"]: s["name"] for s in subjects}
    if not sub_name:
        st.info("Add subjects first.")
        return
    msg = st.session_state.pop(f"{kp}_ms_msg", None)
    if msg:
        st.success(msg)
    levels = ["Primary", "JSS"] if knec else list(SCHOOL_LEVELS)
    if level in levels:        # a school only has its own level
        levels = [level]
    have = {normalize_grade(s.get("grade")) for s in students}
    if not have & {g for v in SCHOOL_LEVELS.values() for g in v}:
        st.info("Upload your students first so they can be classed into grades.")
        return
    lvl = st.radio("Class level", levels, horizontal=True, key=f"{kp}_ms_lvl",
                   index=levels.index(level) if level in levels else 0,
                   format_func=lambda x: f"{x} · {SCHOOL_LEVEL_TXT[x]}")
    grades = [g for g in SCHOOL_LEVELS[lvl] if any(_rule_ok(rules, sid, g) for sid in sub_name)]
    if not grades:
        st.info("You have no classes assigned at this level.")
        return
    cnt = {g: sum(1 for s in students if normalize_grade(s.get("grade")) == g) for g in grades}
    c = st.columns(6 if not knec else 5)
    term = c[0].selectbox("Term", TERMS, key=f"{kp}_ms_term")
    year = int(c[1].number_input("Year", 2020, 2100, date.today().year, key=f"{kp}_ms_year"))
    grade = c[2].selectbox("Grade", grades, key=f"{kp}_ms_grade", format_func=lambda g: f"{grade_label(g)} ({cnt[g]})")
    subs_ok = [sid for sid in sub_name if _rule_ok(rules, sid, grade)]
    if not subs_ok:
        st.info("You have no subjects assigned in this grade.")
        return
    sub = c[3].selectbox("Subject", subs_ok, key=f"{kp}_ms_sub", format_func=lambda i: sub_name[i])
    if knec:
        ttype, prefix = "KNEC Project", "Task"
        c_stream = c[4]
    else:
        ttype = c[4].selectbox("Assessment", TASK_TYPES, key=f"{kp}_ms_type")
        prefix, c_stream = ttype, c[5]
    roster_all = [s for s in students if normalize_grade(s.get("grade")) == grade]
    streams = sorted({normalize_stream(s.get("stream")) for s in roster_all if normalize_stream(s.get("stream"))})
    streams = [x for x in streams if _rule_ok(rules, sub, grade, x)]
    full = _rule_full(rules, sub, grade)
    stream = c_stream.selectbox("Stream", (["All streams"] if full else []) + streams, key=f"{kp}_ms_stream")
    roster = [s for s in roster_all if (stream == "All streams" or normalize_stream(s.get("stream")) == stream)
              and _rule_ok(rules, sub, grade, normalize_stream(s.get("stream")))]
    roster.sort(key=lambda s: (normalize_stream(s.get("stream")), s["name"]))
    if not roster:
        st.info("No students in this class yet.")
        return

    pool = [t for t in tasks if t["task_type"] == ttype and t["subject_id"] == sub and t["term"] == term
            and t["year"] == year and (t.get("grade") or "") == grade]
    tmap = {t["title"]: t for t in pool}
    have_n = max([int(m.group(1)) for t in pool if (m := re.fullmatch(rf"{re.escape(prefix)} (\d+)", t["title"]))],
                 default=0)
    n = int(st.number_input("Number of tasks / columns", 1, 20, max(have_n, 3),
                            key=f"{kp}_ms_n_{ttype}_{sub}_{grade}_{term}_{year}"))
    cols = [f"{prefix} {i}" for i in range(1, n + 1)]
    ctx = {"cols": cols, "prefix": prefix, "ttype": ttype, "sub": sub, "grade": grade, "term": term,
           "year": year, "msg": f"{kp}_ms_msg"}
    # --- confirmation lock: posted sheets stay editable; confirmed ones only the class teacher (or admin) may amend
    admin = rules is None
    e_rules = rules if edit_rules is None else edit_rules
    a_rules = [] if amend_rules is None else amend_rules
    can_post = admin or _covers(e_rules, sub, grade, stream)
    can_amend = admin or _covers(a_rules, sub, grade, stream)
    try:
        lk = [r for r in load("mark_locks", school_id) if r["subject_id"] == sub and r["grade"] == grade
              and r["term"] == term and r["year"] == year and r["task_type"] == ttype]
        lock_ok = True
    except Exception:  # noqa: BLE001
        lk, lock_ok = [], False
        st.caption("⚠️ Confirm/lock is off: run schema_locks.sql once in the Supabase SQL Editor.")
    lstreams = {r["stream"] for r in lk}
    locked = "" in lstreams or (stream in lstreams) or (
        stream == "All streams" and bool(streams) and set(streams) <= lstreams)
    lock_row = next((r for r in lk if r["stream"] in ("", stream)), None)
    can_edit = (can_amend or can_post) if not locked else can_amend
    if locked:
        who = (lock_row or {}).get("confirmed_by") or "the teacher"
        st.warning(f"🔒 Confirmed by {who}. " + ("You can amend it as class teacher." if can_edit
                   else "Only the class teacher can amend it now."))
    elif not can_edit:
        st.info("View only - you are not assigned to enter marks for this class.")
    rows = safe(lambda: sb.table("task_scores").select("task_id,student_id,marks")
                .in_("task_id", [t["id"] for t in pool]).execute().data, "Could not load marks") if pool else []
    old = {(r["task_id"], r["student_id"]): float(r["marks"]) for r in (rows or [])}

    data = {"student_id": ["__max__"] + [s["id"] for s in roster],
            "Student": [MS_MAX_ROW] + [s["name"] for s in roster],
            "Stream": [""] + [normalize_stream(s.get("stream")) for s in roster]}
    for cn in cols:
        t = tmap.get(cn)
        data[cn] = pd.to_numeric(pd.Series(
            [float(t["max_marks"]) if t else None]
            + [old.get((t["id"], s["id"])) if t else None for s in roster]), errors="coerce")
    cfg = {"student_id": None}
    for cn in cols:
        cfg[cn] = st.column_config.NumberColumn(cn, min_value=0.0, step=0.5, format="%g")

    st.markdown(f"**{sub_name[sub]}** · {grade} · {term} {year} · {len(roster)} learners")
    st.caption("Top row = **OUT OF** for each task. Learners follow below - type each mark in line. "
               "Marks above the OUT OF are rejected on save.")
    edited = st.data_editor(
        pd.DataFrame(data), key=f"{kp}_ms_{ttype}_{sub}_{grade}_{term}_{year}_{stream}_{n}", hide_index=True,
        use_container_width=True, disabled=True if not can_edit else ["student_id", "Student", "Stream"],
        column_config=cfg,
        height=min(640, 80 + 35 * (len(roster) + 1)))

    # live results (percent uses only the tasks that have an OUT OF)
    mx = pd.to_numeric(edited.iloc[0][cols], errors="coerce")
    live = [cn for cn in cols if pd.notna(mx[cn]) and mx[cn] > 0]
    if live:
        body = edited.iloc[1:].reset_index(drop=True)
        res, pct = knec_results(body, [{"id": cn, "max_marks": float(mx[cn])} for cn in live],
                                {cn: cn for cn in live}, grade)
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Total OUT OF", f"{mx[live].sum():g}")
        m2.metric("Marked", f"{int(pct.notna().sum())}/{len(body)}")
        m3.metric("Class mean", f"{pct.mean():.1f}%" if pct.notna().any() else "-")
        m4.metric("Highest", f"{pct.max():g}%" if pct.notna().any() else "-")
    removals = [cn for cn in cols if cn in tmap and not (pd.notna(mx[cn]) and mx[cn] > 0)]
    remove_ok = True
    if removals and can_edit:
        remove_ok = st.checkbox(f"Remove {', '.join(removals)} (deletes any marks entered for them)",
                                key=f"{kp}_ms_rm_{sub}_{grade}_{term}_{year}")
    if can_edit:
        by = (st.session_state.get("user") or {}).get("username", "")
        b1, b2, b3 = st.columns([1, 1, 1])
        k0 = f"{kp}_ms_{{}}_{sub}_{grade}_{term}_{year}_{stream}"
        do_post = b1.button("💾 Save amendments" if locked else "💾 Save & post (editable)", type="primary",
                            key=k0.format("save"))
        do_conf = b2.button("✅ Confirm & lock", key=k0.format("conf"), disabled=locked or not lock_ok,
                            help="After confirming, only the class teacher can change these marks.")
        if locked and can_amend and lock_ok and b3.button("🔓 Reopen for editing", key=k0.format("open")):
            if safe(lambda: sb.table("mark_locks").delete().eq("school_id", school_id)
                    .eq("subject_id", sub).eq("grade", grade).eq("term", term).eq("year", year)
                    .eq("task_type", ttype).execute(), "Could not reopen") is not None:
                refresh()
                st.rerun()
        if do_post or do_conf:
            if _ms_save(school_id, ctx, edited.reset_index(drop=True), old, tmap, remove_ok):
                if do_conf:
                    safe(lambda: sb.table("mark_locks").upsert(
                        {"school_id": school_id, **_lock_key(ctx, stream), "confirmed_by": by,
                         "confirmed_at": datetime.now(timezone.utc).isoformat()},
                        on_conflict="school_id,subject_id,grade,stream,term,year,task_type").execute(),
                        "Marks saved but could not be locked")
                    refresh()
                st.rerun()
    if live:
        st.markdown("##### Results preview")
        st.dataframe(res, use_container_width=True, hide_index=True)
        st.caption("Levels: " + level_legend())

    with st.expander("📥 Teacher sheet - download, fill offline, upload", expanded=False):
        st.caption("Give each teacher the sheet for their own subject. They fill it in Excel and send it back; "
                   "upload it here and the OUT OF row and every mark are checked and saved in one go.")
        title = f"{sub_name[sub]} · {class_label(grade_label(grade), '' if stream == 'All streams' else stream)} · {term} {year}"
        maxes = {cn: float(mx[cn]) for cn in cols if pd.notna(mx[cn]) and mx[cn] > 0}
        dlk = f"{kp}_ms_dl_{sub}_{grade}_{term}_{year}_{stream}"
        if st.button("📄 Prepare sheet for download", key=dlk + "_prep"):
            st.session_state[dlk] = _ms_template(title, cols, maxes, roster)
        if dlk in st.session_state:
            data_, ext_, mime_ = st.session_state[dlk]
            st.download_button(f"⬇️ Download .{ext_}", data_, mime=mime_, key=dlk,
                               file_name=f"{_slug(sub_name[sub])}-{_slug(grade)}-{_slug(term)}-{year}.{ext_}")
        up = st.file_uploader("Upload the filled sheet (.xlsx or .csv)", type=["xlsx", "csv"], disabled=not can_edit,
                              key=f"{kp}_ms_up_{sub}_{grade}_{term}_{year}_{stream}")
        if up is not None:
            frame, problems = safe(lambda: _ms_read_upload(up, cols, roster), "Could not read the file") or (None, [])
            for p in problems:
                st.warning(p)
            if frame is not None:
                st.write(f"Read **{len(frame) - 1}** learner(s) from the file.")
                if st.button("✅ Import and save", key=f"{kp}_ms_imp_{sub}_{grade}_{term}_{year}_{stream}"):
                    if _ms_save(school_id, ctx, frame, old, tmap, True):
                        st.rerun()


# ---------------------------------------------------------------------------
# Online classes & revision materials (tables/bucket: schema_online.sql)
# ---------------------------------------------------------------------------
EAT = timezone(timedelta(hours=3))                 # East Africa Time (Kenya has no daylight saving)
JITSI_DOMAIN = os.getenv("JITSI_DOMAIN", "meet.jit.si")   # set your own Jitsi server here if you have one
MATERIALS_BUCKET = "materials"                     # private Supabase Storage bucket
MATERIAL_TYPES = ["Revision notes", "Past paper", "Marking scheme", "Assignment", "Video / link", "Other"]
PLATFORM_JITSI = "Jitsi Meet (free - link is created for you)"
PLATFORM_OTHER = "Google Meet / Zoom / other (paste the link)"
FILE_ICONS = {"pdf": "📕", "doc": "📘", "docx": "📘", "ppt": "📙", "pptx": "📙", "xls": "📗", "xlsx": "📗",
              "jpg": "🖼️", "jpeg": "🖼️", "png": "🖼️", "mp4": "🎞️", "mp3": "🎧", "txt": "📄", "zip": "🗜️"}


def _slug(s: str, n: int = 24) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(s).lower()).strip("-")[:n] or "class"


def _sign(bucket: str, path: str, seconds: int):
    try:
        r = sb.storage.from_(bucket).create_signed_url(path, seconds)
        url = r.get("signedURL") or r.get("signedUrl")
        if url and url.startswith("/"):
            url = f"{SUPABASE_URL}/storage/v1{url}"
        return url
    except Exception:  # noqa: BLE001
        return None


@st.cache_data(ttl=3000, show_spinner=False)
def material_url(path: str):
    return _sign(MATERIALS_BUCKET, path, 3600)


def _dt(x):
    return pd.to_datetime(x, utc=True).to_pydatetime()


def class_window(c):
    s = _dt(c["starts_at"])
    return s, s + timedelta(minutes=int(c["duration_min"]))


def class_state(c, now) -> str:
    """'live' from 15 minutes before the start until the end; otherwise upcoming / ended."""
    s, e = class_window(c)
    if now < s - timedelta(minutes=15):
        return "upcoming"
    return "live" if now < e else "ended"


def class_when(c) -> str:
    s, e = class_window(c)
    s, e = s.astimezone(EAT), e.astimezone(EAT)
    return f"{s.strftime('%a %d %b %Y, %H:%M')} – {e.strftime('%H:%M')} EAT"


def open_button(label: str, url: str, key: str):
    if hasattr(st, "link_button"):
        st.link_button(label, url, use_container_width=True)
    else:
        st.markdown(f"[{label}]({url})")


def class_roster(students: list, c: dict) -> list:
    g, s = (c.get("grade") or "").strip(), (c.get("stream") or "").strip()
    return [x for x in students
            if (not g or normalize_grade(x.get("grade")) == g)
            and (not s or normalize_stream(x.get("stream")) == s)]


def render_online(school_id: str, school_name: str, username: str):
    students = load("students", school_id)
    subjects = load("subjects", school_id)
    class_streams = safe(lambda: load("class_streams", school_id), "Could not load streams") or []
    tabs = st.tabs(["📺 Online classes", "📚 Revision materials"])
    with tabs[0]:
        _online_classes(school_id, school_name, username, students, subjects, class_streams)
    with tabs[1]:
        _materials(school_id, username, subjects, class_streams, students)


# ------------------------------- Online classes -------------------------------
def _online_classes(school_id, school_name, username, students, subjects, class_streams):
    classes = safe(lambda: sb.table("online_classes").select("*").eq("school_id", school_id)
                   .order("starts_at").execute().data, "Run schema_online.sql first") or []
    mats = safe(lambda: sb.table("learning_materials").select("*").eq("school_id", school_id)
                .execute().data, "Could not load materials") or []
    sub_name = {s["id"]: s["name"] for s in subjects}
    now = datetime.now(timezone.utc)

    msg = st.session_state.pop("class_msg", None)
    if msg:
        st.success(msg)

    for c in [c for c in classes if class_state(c, now) == "live"]:
        s, _ = class_window(c)
        word = "Starting soon" if now < s else "Live now"
        st.markdown(
            f'<div class="live-banner"><span class="dot"></span><b>{word}</b> · {html.escape(c["title"])} · '
            f'{html.escape(class_label(c.get("grade"), c.get("stream")) if c.get("grade") else "All classes")}'
            f'</div>', unsafe_allow_html=True)

    # ---- schedule ----
    with st.expander("➕ Schedule a class", expanded=not classes):
        grade = st.selectbox("Class grade (leave blank for the whole school)", [""] + school_grades(), key="oc_grade", format_func=lambda g: grade_label(g) if g else "")
        with st.form("new_online_class", clear_on_submit=True):
            c1, c2 = st.columns(2)
            title = c1.text_input("Lesson title", placeholder="e.g. Fractions revision")
            sub = c2.selectbox("Subject", [""] + list(sub_name), format_func=lambda i: sub_name.get(i, "(none)"))
            c3, c4, c5, c6 = st.columns(4)
            stream = c3.selectbox("Stream", [""] + streams_for(grade, class_streams, students),
                                  format_func=lambda s: s or "All streams")
            day = c4.date_input("Date", datetime.now(EAT).date())
            clock = c5.time_input("Start time (EAT)", datetime.now(EAT).replace(second=0, microsecond=0).time())
            mins = c6.number_input("Minutes", 5, 480, 40, step=5)
            platform = st.radio("Where will you teach?", [PLATFORM_JITSI, PLATFORM_OTHER], horizontal=True)
            link = st.text_input("Meeting link (only for Google Meet / Zoom / other)")
            notes = st.text_area("Notes for the class (optional)", height=70)
            if st.form_submit_button("Schedule class") and title.strip():
                if platform == PLATFORM_OTHER and not link.strip().lower().startswith("http"):
                    st.error("Paste the full meeting link, starting with https://")
                else:
                    url = (link.strip() if platform == PLATFORM_OTHER else
                           f"https://{JITSI_DOMAIN}/{_slug(school_id, 10)}-{_slug(title)}-{uuid.uuid4().hex[:8]}")
                    starts = datetime.combine(day, clock, tzinfo=EAT).astimezone(timezone.utc).isoformat()
                    res = safe(lambda: sb.table("online_classes").insert({
                        "school_id": school_id, "title": title.strip(), "subject_id": sub or None,
                        "grade": grade, "stream": stream, "starts_at": starts, "duration_min": int(mins),
                        "platform": "Jitsi" if platform == PLATFORM_JITSI else "Other",
                        "meeting_url": url, "notes": notes.strip(), "created_by": username,
                    }).execute(), "Could not schedule the class")
                    if res is not None:
                        st.session_state["class_msg"] = "Class scheduled. Share the link with your learners below."
                        st.rerun()

    # ---- list ----
    show = st.radio("Show", ["Upcoming & live", "Past classes", "All"], horizontal=True, key="oc_show")
    if show == "Upcoming & live":
        view = [c for c in classes if class_state(c, now) != "ended"]
    elif show == "Past classes":
        view = [c for c in reversed(classes) if class_state(c, now) == "ended"]
    else:
        view = list(reversed(classes))
    if not view:
        st.info("No classes to show yet.")
    for c in view:
        _class_card(school_id, school_name, c, now, students, sub_name, mats)


def _class_card(school_id, school_name, c, now, students, sub_name, mats):
    state = class_state(c, now)
    badge = {"live": "🟢 Live", "upcoming": "🕒 Upcoming", "ended": "⚪ Ended"}[state]
    cls = class_label(c.get("grade"), c.get("stream")) if c.get("grade") else "All classes"
    with st.container(border=True):
        h1, h2 = st.columns([4, 1])
        h1.markdown(f"**{html.escape(c['title'])}**  \n{sub_name.get(c.get('subject_id'), 'No subject')} · {cls}  \n"
                    f"{class_when(c)}")
        h2.markdown(f"**{badge}**")
        if c.get("notes"):
            st.caption(c["notes"])

        b1, b2 = st.columns([1, 2])
        with b1:
            if state != "ended":
                open_button("🎥 Start / join class", c["meeting_url"], f"join_{c['id']}")
        with b2:
            st.code(c["meeting_url"], language=None)

        if c.get("platform") == "Jitsi" and state != "ended":
            if st.toggle("Open inside the portal", key=f"emb_{c['id']}",
                         help="The free public Jitsi server may limit embedded sessions. "
                              "If it does, use the Start / join button instead."):
                room = f"{c['meeting_url']}#userInfo.displayName=%22Teacher%22"
                components.html(
                    f'<iframe src="{room}" allow="camera; microphone; fullscreen; display-capture; autoplay" '
                    f'style="width:100%;height:560px;border:0;border-radius:12px"></iframe>', height=575)

        attached = [m for m in mats if m.get("class_id") == c["id"]]
        if attached:
            st.markdown("**📎 Class materials**")
            for m in attached:
                _material_line(m)

        roster = class_roster(students, c)
        with st.expander(f"📲 Send SMS reminder ({len(roster)} learners in this class)"):
            phones = sorted({x["phone"] for x in roster if x.get("phone")})
            text = st.text_area("Message", f"{school_name}: online class '{c['title']}' - {class_when(c)}. "
                                f"Join: {c['meeting_url']}", key=f"smsmsg_{c['id']}", height=90)
            st.caption(f"{len(phones)} phone number(s) will receive this. SMS charges apply.")
            if st.button("Send SMS", key=f"sms_{c['id']}", disabled=not phones):
                result = send_bulk_sms(phones, text, school_id)
                st.success("SMS sent.") if result["success"] else st.error(result["error"])

        with st.expander("📝 Class register"):
            if not roster:
                st.info("No students in this class yet.")
            else:
                roster = sorted(roster, key=lambda x: (normalize_stream(x.get("stream")), x["name"]))
                rows = safe(lambda: sb.table("online_class_attendance").select("student_id,present")
                            .eq("class_id", c["id"]).execute().data, "Could not load register") or []
                old = {r["student_id"]: r["present"] for r in rows}
                df = pd.DataFrame({"student_id": [x["id"] for x in roster], "Student": [x["name"] for x in roster],
                                   "Stream": [normalize_stream(x.get("stream")) for x in roster],
                                   "Present": [bool(old.get(x["id"], False)) for x in roster]})
                ed = st.data_editor(df, key=f"reg_{c['id']}", hide_index=True, use_container_width=True,
                                    disabled=["student_id", "Student", "Stream"],
                                    column_config={"student_id": None, "Present": st.column_config.CheckboxColumn("Present")})
                st.caption(f"{int(ed['Present'].sum())} of {len(ed)} present")
                if st.button("💾 Save register", key=f"regsave_{c['id']}"):
                    recs = [{"school_id": school_id, "class_id": c["id"], "student_id": r.student_id,
                             "present": bool(r.Present)} for r in ed.itertuples()]
                    if safe(lambda: sb.table("online_class_attendance").upsert(
                            recs, on_conflict="class_id,student_id").execute(), "Could not save register") is not None:
                        st.success("Register saved.")

        with st.expander("🗑️ Delete this class"):
            if st.checkbox("I understand", key=f"delok_{c['id']}") and st.button("Delete class", key=f"del_{c['id']}"):
                if safe(lambda: sb.table("online_classes").delete().eq("id", c["id"]).execute(),
                        "Could not delete class") is not None:
                    st.rerun()


# ----------------------------- Revision materials -----------------------------
def _material_line(m):
    ext = (m.get("file_name") or "").rsplit(".", 1)[-1].lower()
    icon = "🔗" if m.get("link_url") and not m.get("file_path") else FILE_ICONS.get(ext, "📄")
    url = m.get("link_url") if not m.get("file_path") else material_url(m["file_path"])
    if url:
        st.markdown(f"{icon} [{m['title']}]({url})" + (f" · {m['file_name']}" if m.get("file_name") else ""))
    else:
        st.markdown(f"{icon} {m['title']} (link unavailable)")


def _mat_actions(m):
    a, b = st.columns(2)
    if m.get("file_path") and a.button("🔗 7-day share link", key=f"shr_{m['id']}"):
        url = _sign(MATERIALS_BUCKET, m["file_path"], 7 * 24 * 3600)
        if url:
            st.code(url, language=None)
            st.caption("Anyone with this link can open the file until it expires.")
        else:
            st.error("Could not create a link.")
    if b.checkbox("Delete", key=f"mdc_{m['id']}") and b.button("Confirm delete", key=f"md_{m['id']}"):
        if m.get("file_path"):
            safe(lambda: sb.storage.from_(MATERIALS_BUCKET).remove([m["file_path"]]), "Could not delete file")
        if safe(lambda: sb.table("learning_materials").delete().eq("id", m["id"]).execute(),
                "Could not delete record") is not None:
            st.rerun()


def _materials(school_id, username, subjects, class_streams, students):
    sub_name = {s["id"]: s["name"] for s in subjects}
    classes = safe(lambda: sb.table("online_classes").select("id,title,starts_at").eq("school_id", school_id)
                   .order("starts_at", desc=True).execute().data, "Run schema_online.sql first") or []
    cls_name = {c["id"]: f"{c['title']} ({_dt(c['starts_at']).astimezone(EAT).strftime('%d %b %Y %H:%M')})"
                for c in classes}

    msg = st.session_state.pop("mat_msg", None)
    if msg:
        st.success(msg)

    with st.expander("⬆️ Upload revision material", expanded=True):
        st.caption(LIMITS_TEXT)
        grade = st.selectbox("Grade (leave blank for all)", [""] + school_grades(), key="mt_grade",
                             format_func=lambda g: grade_label(g) if g else "")
        with st.form("upload_material", clear_on_submit=True):
            c1, c2, c3 = st.columns(3)
            title = c1.text_input("Title", placeholder="e.g. Fractions revision notes")
            cat = c2.selectbox("Type", MATERIAL_TYPES)
            sub = c3.selectbox("Subject", [""] + list(sub_name), format_func=lambda i: sub_name.get(i, "(none)"))
            c4, c5 = st.columns(2)
            stream = c4.selectbox("Stream", [""] + streams_for(grade, class_streams, students),
                                  format_func=lambda s: s or "All streams")
            cls = c5.selectbox("Attach to an online class (optional)", [""] + list(cls_name),
                               format_func=lambda i: cls_name.get(i, "(none)"))
            desc = st.text_area("Description (optional)", height=70)
            files = st.file_uploader("Files", accept_multiple_files=True, type=ALLOWED_EXT, help=LIMITS_TEXT)
            link = st.text_input("...or paste a link (YouTube, Google Drive, website)")
            if st.form_submit_button("Add to library", type="primary"):
                if not files and not link.strip():
                    st.error("Choose a file or paste a link.")
                elif link.strip() and not link.strip().lower().startswith("http"):
                    st.error("The link must start with https://")
                else:
                    base = {"school_id": school_id, "category": cat, "subject_id": sub or None, "grade": grade,
                            "stream": stream, "class_id": cls or None, "description": desc.strip(),
                            "uploaded_by": username}
                    added = 0
                    if link.strip():
                        if safe(lambda: sb.table("learning_materials").insert(
                                {**base, "title": title.strip() or link.strip()[:60], "link_url": link.strip()}).execute(),
                                "Could not save the link") is not None:
                            added += 1
                    for f, _kind in check_files(files):
                        data = f.getvalue()
                        clean = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in f.name)
                        path = f"{school_id}/{uuid.uuid4().hex[:8]}_{clean}"
                        up = safe(lambda: sb.storage.from_(MATERIALS_BUCKET).upload(
                            path, data, {"content-type": f.type or "application/octet-stream"}),
                            f"Upload failed for {f.name}")
                        if up is None:
                            continue
                        rec = safe(lambda: sb.table("learning_materials").insert({
                            **base, "title": title.strip() or f.name, "file_path": path, "file_name": f.name,
                            "file_type": f.type or "", "size_bytes": len(data)}).execute(),
                            "Could not save the material record")
                        if rec is None:
                            safe(lambda: sb.storage.from_(MATERIALS_BUCKET).remove([path]), "Cleanup failed")
                        else:
                            added += 1
                    if added:
                        st.session_state["mat_msg"] = f"Added {added} item(s) to the library."
                        st.rerun()

    mats = safe(lambda: sb.table("learning_materials").select("*").eq("school_id", school_id)
                .order("uploaded_at", desc=True).execute().data, "Could not load materials") or []
    st.markdown("##### Library")
    if not mats:
        st.info("Nothing uploaded yet.")
        return
    media_strip(mats)
    f1, f2, f3, f4 = st.columns(4)
    fs = f1.selectbox("Subject", ["All"] + list(sub_name), format_func=lambda i: sub_name.get(i, "All subjects"), key="ml_sub")
    fg = f2.selectbox("Grade", ["All"] + sorted({m["grade"] for m in mats if m.get("grade")}, key=grade_sort_key),
                      key="ml_grade", format_func=lambda g: g if g == "All" else grade_label(g))
    ft = f3.selectbox("Type", ["All"] + MATERIAL_TYPES, key="ml_type")
    q = f4.text_input("Search title", key="ml_q").strip().lower()
    view = [m for m in mats
            if (fs == "All" or m.get("subject_id") == fs) and (fg == "All" or m.get("grade") == fg)
            and (ft == "All" or m.get("category") == ft) and (not q or q in m["title"].lower())]
    st.caption(f"{len(view)} of {len(mats)} item(s)")
    if not view:
        st.info("Nothing matches these filters.")
    cols = st.columns(2)
    for n, m in enumerate(view):
        with cols[n % 2]:
            url = m.get("link_url") if not m.get("file_path") else material_url(m["file_path"])
            meta = " · ".join(x for x in [
                m.get("category"), sub_name.get(m.get("subject_id")),
                class_label(m.get("grade"), m.get("stream")) if m.get("grade") else "All classes",
                f"by {m['uploaded_by']}" if m.get("uploaded_by") else "",
                str(m.get("uploaded_at", ""))[:10]] if x)
            item_card(m, url, meta, key=m["id"], actions=lambda m=m: _mat_actions(m))



# ---------------------------------------------------------------------------
# UI helpers (hero banner, stat cards, chips)
# ---------------------------------------------------------------------------
def _tab_results(school_id, students, subjects, tasks):
    """Results by year and term for the whole school, one grade, or one class (grade + stream)."""
    scores = load("task_scores", school_id)
    all_m, _, _ = build_board(students, subjects, tasks, scores)
    if all_m is None or all_m.empty:
        st.info("Results will appear here once marks are saved.")
        return
    c1, c2, c3 = st.columns(3)
    year = c1.selectbox("Year", sorted(all_m["year"].unique().tolist(), reverse=True), key="rs_year")
    term = c2.selectbox("Term", ["All"] + TERMS, key="rs_term", format_func=lambda t: t if t != "All" else "Whole year")
    scope = c3.radio("Show results for", ["Whole school", "Grade", "Class (grade + stream)"],
                     horizontal=True, key="rs_scope")
    _, board, _ = build_board(students, subjects, tasks, scores, term, year)
    if board is None:
        st.info("No marks match these filters.")
        return

    grade = stream = None
    if scope != "Whole school":
        grades = sorted({g for g in board["Grade"] if g}, key=grade_sort_key)
        if not grades:
            st.info("Students need a grade before results can be shown by class.")
            return
        d1, d2 = st.columns(2)
        grade = d1.selectbox("Grade", grades, key="rs_grade")
        if scope.startswith("Class"):
            opts = sorted({s for s in board[board["Grade"] == grade]["Stream"]}) or [""]
            stream = d2.selectbox("Stream", opts, key="rs_stream", format_func=lambda s: s or "(no stream)")

    view_key = (year, term, scope, grade, stream)
    if st.button("📊 View results", type="primary", key="rs_go"):
        st.session_state["rs_view"] = view_key
    if st.session_state.get("rs_view") != view_key:
        st.caption("Pick the year, term and class, then press **View results**.")
        return

    v = board.copy()
    if grade:
        v = v[v["Grade"] == grade]
    if stream is not None:
        v = v[v["Stream"] == stream]
    if v.empty:
        st.info("No marks for this selection yet.")
        return
    v = v.sort_values(["Average %", "Student"], ascending=[False, True])
    v["_r"] = v["Average %"].rank(ascending=False, method="min")
    n = len(v)
    v["Position"] = [_pos_label(r, f"{int(r)}/{n}") for r in v["_r"]]
    v["Level"] = [level_for(p, g) for p, g in zip(v["Average %"], v["Grade"])]

    subs = [s["name"] for s in subjects]          # every subject on the school's list, marked or not
    for name in subs:
        if name not in v.columns:
            v[name] = None
    show = ["Position", "Student", "Grade", "Stream"] + subs + ["Average %", "Level"]

    if scope == "Whole school":
        where = "Whole school"
    elif stream is not None:
        where = class_label(grade, stream)
    else:
        where = grade
    term_txt = "Whole year" if term == "All" else term
    st.markdown(f"#### {where} · {year} · {term_txt}")

    avg = v["Average %"]
    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Learners", n)
    k2.metric("Mean", f"{avg.mean():.1f}%")
    k3.metric("Highest", f"{avg.max():g}%")
    k4.metric("Lowest", f"{avg.min():g}%")

    st.dataframe(v[show], use_container_width=True, hide_index=True)
    st.caption(level_legend())

    st.markdown("##### Subject performance")
    rows = []
    for name in subs:
        vals = pd.to_numeric(v[name], errors="coerce")
        tally: dict = {}
        for p, g in zip(vals, v["Grade"]):
            if pd.notna(p):
                code = level_for(p, g)
                tally[code] = tally.get(code, 0) + 1
        rows.append({"Subject": name, "Learners marked": int(vals.notna().sum()),
                     "Mean %": round(float(vals.mean()), 1) if vals.notna().any() else None,
                     "Levels": " · ".join(f"{c} ×{k}" for c, k in tally.items())})
    st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)

    st.download_button("⬇️ Download results (CSV)", v[show].to_csv(index=False).encode(),
                       f"results_{where}_{year}_{term_txt}.csv".replace(" ", "_"), "text/csv")


# ---------------------------------------------------------------------------
# Messaging: owner <-> schools, saved in the app (table: messages)
# ---------------------------------------------------------------------------
def post_to_schools(school_ids: list, body: str, title: str = "") -> bool:
    """Owner posts a notice to each selected school's inbox (in-app, no SMS)."""
    rows = [{"school_id": sid, "sender_role": "owner", "title": title.strip() or None,
             "sender": st.session_state.user["username"], "body": body.strip()} for sid in school_ids]
    return safe(lambda: sb.table("messages").insert(rows).execute(), "Could not post messages") is not None


def _bubbles(msgs: list, can_delete=None):
    for m in msgs:
        who = "assistant" if m["sender_role"] == "owner" else "user"
        with st.chat_message(who):
            st.markdown(f"**{html.escape(m['sender'])}** · {str(m['created_at'])[:16].replace('T', ' ')}")
            if m.get("title"):
                st.markdown(f"##### 📌 {html.escape(m['title'])}")
            st.write(m["body"])
            if can_delete and can_delete(m):
                with st.popover("🗑️ Delete"):
                    st.caption("This permanently removes the message from the conversation. It cannot be undone.")
                    if st.button("Delete message", key=f"msgdel_{m['id']}", type="primary"):
                        if safe(lambda: sb.table("messages").delete().eq("id", m["id"]).execute(),
                                "Could not delete the message") is not None:
                            st.rerun()


def render_school_messages(school_id: str, username: str):
    """School inbox: messages from the owner, plus a reply box."""
    st.subheader("Inbox")
    msgs = safe(lambda: sb.table("messages").select("*").eq("school_id", school_id)
                .order("created_at").execute().data, "Could not load messages") or []
    if any(m["sender_role"] == "owner" and not m["read_by_school"] for m in msgs):
        safe(lambda: sb.table("messages").update({"read_by_school": True}).eq("school_id", school_id)
             .eq("sender_role", "owner").execute(), "Could not mark messages read")
    if not msgs:
        st.info("No messages yet.")
    else:
        _bubbles(msgs[-50:], can_delete=lambda m: m["sender_role"] == "school")
    with st.form("school_reply", clear_on_submit=True):
        body = st.text_area("Write to the owner", max_chars=1000)
        if st.form_submit_button("Send") and body.strip():
            if safe(lambda: sb.table("messages").insert({
                    "school_id": school_id, "sender_role": "school",
                    "sender": username, "body": body.strip()}).execute(), "Could not send") is not None:
                st.rerun()


def render_owner_conversations():
    """Owner view: pick a school, read its messages, reply."""
    schools = sb.table("schools").select("id,name").execute().data or []
    if not schools:
        st.info("No schools registered yet.")
        return
    sname = {s["id"]: s["name"] for s in schools}
    new = safe(lambda: sb.table("messages").select("school_id").eq("sender_role", "school")
               .eq("read_by_owner", False).execute().data, "Could not check new messages") or []
    unread: dict = {}
    for r in new:
        unread[r["school_id"]] = unread.get(r["school_id"], 0) + 1
    sid = st.selectbox("School", list(sname), key="oc_school",
                       format_func=lambda i: sname[i] + (f"  ·  {unread[i]} new" if unread.get(i) else ""))
    msgs = safe(lambda: sb.table("messages").select("*").eq("school_id", sid)
                .order("created_at").execute().data, "Could not load messages") or []
    if unread.get(sid):
        safe(lambda: sb.table("messages").update({"read_by_owner": True}).eq("school_id", sid)
             .eq("sender_role", "school").execute(), "Could not mark messages read")
    if not msgs:
        st.info("No messages with this school yet.")
    else:
        _bubbles(msgs[-50:], can_delete=lambda m: True)
    with st.form("owner_reply", clear_on_submit=True):
        body = st.text_area(f"Message to {sname[sid]}", max_chars=1000)
        if st.form_submit_button("Send") and body.strip():
            if post_to_schools([sid], body):
                st.rerun()


def unread_count(role: str, school_id) -> int:
    """Unread messages for the signed-in user (owner: replies from schools; school: notices from owner)."""
    try:
        q = sb.table("messages").select("id", count="exact")
        if role == "SuperAdmin":
            q = q.eq("sender_role", "school").eq("read_by_owner", False)
        else:
            q = q.eq("school_id", school_id).eq("sender_role", "owner").eq("read_by_school", False)
        return q.execute().count or 0
    except Exception:  # noqa: BLE001
        return 0


def _owner_composer():
    """Owner sends a notice to all schools or chosen schools (appears in each school's inbox)."""
    schools = sb.table("schools").select("id,name").execute().data or []
    sname = {s["id"]: s["name"] for s in schools}
    st.markdown("##### ✍️ Send a notice")
    with st.form("notice_form", clear_on_submit=True):
        aud = st.radio("Send to", ["All schools", "Selected schools"], horizontal=True)
        picks = st.multiselect("Schools", list(sname), format_func=lambda i: sname[i])
        title = st.text_input("Title (optional)", placeholder="e.g. Half-term holiday notice")
        body = st.text_area("Notice", max_chars=1000)
        if st.form_submit_button("📨 Send notice"):
            targets = list(sname) if aud == "All schools" else picks
            if not body.strip():
                st.error("Write the notice first.")
            elif not targets:
                st.error("Choose at least one school.")
            elif post_to_schools(targets, body, title):
                st.success(f"Notice sent to {len(targets)} school(s).")


def render_messages_page(role: str, school_id, username: str):
    """The Messages page opened from the envelope icon. Notices and replies stay inside the app."""
    if st.button("← Back to dashboard", key="msg_back"):
        st.session_state.view = None
        st.rerun()
    if role == "SuperAdmin":
        t_send, t_conv = st.tabs(["✍️ Send notice", "💬 Conversations"])
        with t_send:
            _owner_composer()
        with t_conv:
            render_owner_conversations()
    else:
        render_school_messages(school_id, username)


def hero(title: str, subtitle: str = "", cls: str = ""):
    st.markdown(f'<div class="hero {cls}"><h1>{title}</h1><p>{subtitle}</p></div>', unsafe_allow_html=True)


def stat_card(label: str, value, icon: str, tone: str) -> str:
    return (f'<div class="stat-card {tone}"><div class="stat-icon">{icon}</div>'
            f'<div><div class="stat-value">{value}</div><div class="stat-label">{label}</div></div></div>')


def class_chips(counts: dict) -> str:
    chips = "".join(
        f'<span class="chip"><b>{html.escape(str(g))}</b><i>{n}</i></span>'
        for g, n in counts.items())
    return f'<div class="chip-row">{chips}</div>'


# ---------------------------------------------------------------------------
# Students: grades + streams, bulk upload, class management
# ---------------------------------------------------------------------------
STANDARD_GRADES = (["PP1", "PP2"] + [f"Grade {n}" for n in range(1, 13)]
                   + [f"Form {n}" for n in range(1, 5)])
NO_COL = "— none —"


def school_grades() -> list:
    """Grades this school can have: one level only (Primary 1-6, JSS 7-9, Senior 10, 11, Form Four)."""
    lv = st.session_state.get("school_level")
    return list(SCHOOL_LEVELS.get(lv) or [g for v in SCHOOL_LEVELS.values() for g in v])


ALIASES = {
    "name": ["name", "student", "student name", "full name", "fullname", "pupil", "pupil name",
             "learner", "learner name"],
    "grade": ["grade", "class", "form", "level", "std", "standard", "year"],
    "stream": ["stream", "streams", "section", "class stream"],
    "admission": ["admission no", "admission number", "admission", "adm no", "adm", "adm no.", "admno", "reg no"],
    "parent": ["parent", "parent name", "guardian", "guardian name", "parent/guardian", "parent or guardian"],
    "phone": ["phone", "phone number", "mobile", "tel", "telephone", "contact",
              "parent phone", "guardian phone", "parent contact", "parent phone number"],
}


def normalize_grade(raw) -> str:
    """'grade7', 'G7', 'Class 7', 'STD 7', '7A' -> 'Grade 7'; 'pp 1' -> 'PP1'; 'form 2' -> 'Form 2'."""
    if raw is None or (not isinstance(raw, str) and pd.isna(raw)):
        return ""
    s = str(raw).strip()
    if not s or s.lower() in ("nan", "none", "null"):
        return ""
    t = re.sub(r"[_\-./]+", " ", s.lower()).strip()
    m = re.search(r"\bpp\s*([12])\b", t)
    if m:
        return f"PP{m.group(1)}"
    t = re.sub(r"\bform\s+(one|two|three|four)\b", lambda mm: f"form {_WORDS[mm.group(1)]}", t)
    n = re.search(r"(\d{1,2})", t)
    if n:
        num = int(n.group(1))
        if "form" in t and 1 <= num <= 4:
            return f"Form {num}"
        if 1 <= num <= 12:
            return f"Grade {num}"
    return s.title()


def normalize_stream(raw) -> str:
    """'east' -> 'East', 'a' -> 'A', 'Stream B' -> 'B'."""
    if raw is None or (not isinstance(raw, str) and pd.isna(raw)):
        return ""
    s = re.sub(r"\bstream\b", "", str(raw), flags=re.I)
    s = re.sub(r"\s+", " ", s).strip(" ()[]:,;-_./")
    if not s or s.lower() in ("nan", "none", "null"):
        return ""
    return s.upper() if len(s) <= 2 else s.title()


def split_grade_stream(raw) -> tuple:
    """'7A' -> ('Grade 7','A'); 'Grade 7 East' -> ('Grade 7','East'); '7' -> ('Grade 7','')."""
    grade = normalize_grade(raw)
    if not grade or grade not in STANDARD_GRADES:
        return grade, ""
    t = re.sub(r"[_\-./]+", " ", str(raw)).strip()
    if grade.startswith("PP"):
        m = re.match(r"^pp\s*[12]\s*(.*)$", t, re.I)
    else:
        m = re.match(r"^(?:grade|class|std|standard|form|year|gr|g)?\s*(\d{1,2})\s*(.*)$", t, re.I)
    return grade, normalize_stream(m.groups()[-1]) if m else ""


def class_label(grade: str, stream: str = "") -> str:
    grade, stream = (grade or "").strip(), (stream or "").strip()
    return f"{grade} {stream}".strip() if grade else "Unassigned"


def grade_sort_key(g: str):
    if not g or g == "Unassigned":
        return (len(STANDARD_GRADES) + 1, "")
    return (STANDARD_GRADES.index(g) if g in STANDARD_GRADES else len(STANDARD_GRADES), g)


def streams_for(grade: str, class_streams: list, students: list) -> list:
    out = {r["stream"] for r in class_streams if r["grade"] == grade and (r.get("stream") or "").strip()}
    out |= {(s.get("stream") or "").strip() for s in students
            if (s.get("grade") or "") == grade and (s.get("stream") or "").strip()}
    return sorted(out)


def normalize_phone(raw) -> str:
    """Kenyan numbers -> +2547XXXXXXXX (needed by Africa's Talking SMS)."""
    if raw is None or (not isinstance(raw, str) and pd.isna(raw)):
        return ""
    s = str(raw).strip()
    if re.fullmatch(r"\d+\.0", s):        # Excel turned the number into a float
        s = s[:-2]
    s = re.sub(r"[^\d+]", "", s)
    if not s:
        return ""
    if s.startswith("+"):
        return s
    if s.startswith("254") and len(s) == 12:
        return "+" + s
    if s.startswith("0") and len(s) == 10:
        return "+254" + s[1:]
    if len(s) == 9 and s[0] in "71":
        return "+254" + s
    return s


def tidy_name(raw) -> str:
    if raw is None or (not isinstance(raw, str) and pd.isna(raw)):
        return ""
    s = re.sub(r"\s+", " ", str(raw)).strip()
    if s.lower() in ("nan", "none", "null"):
        return ""
    return s.title() if (s.isupper() or s.islower()) else s


def detect_columns(cols: list) -> dict:
    low = {str(c).lower().strip(): c for c in cols}
    return {field: next((low[n] for n in names if n in low), None) for field, names in ALIASES.items()}


def read_upload(f, sheet_key: str) -> pd.DataFrame:
    data = f.getvalue()
    if f.name.lower().endswith(".csv"):
        try:
            df = pd.read_csv(io.BytesIO(data), dtype=str, keep_default_na=False, encoding="utf-8-sig")
        except UnicodeDecodeError:
            df = pd.read_csv(io.BytesIO(data), dtype=str, keep_default_na=False, encoding="latin-1")
    else:
        try:
            xl = pd.ExcelFile(io.BytesIO(data))
        except ImportError:
            st.error("Excel files cannot be read on this server yet (the 'openpyxl' package is missing). "
                     "Please upload the **.csv** version of your list instead - in Excel use "
                     "File > Save As > CSV. Or add `openpyxl` to requirements.txt and restart the app.")
            st.stop()
        sheet = xl.sheet_names[0]
        if len(xl.sheet_names) > 1:
            sheet = st.selectbox("Sheet", xl.sheet_names, key=sheet_key)
        df = xl.parse(sheet, dtype=str).fillna("")
    df.columns = [str(c).strip() for c in df.columns]
    mask = df.apply(lambda r: any(str(v).strip() for v in r), axis=1)
    return df[mask].reset_index(drop=True)


def _sorted_counts(pairs) -> dict:
    """pairs: iterable of (grade, stream) -> {label: count} in grade/stream order."""
    tally: dict = {}
    for g, s in pairs:
        tally[(g or "", s or "")] = tally.get((g or "", s or ""), 0) + 1
    keys = sorted(tally, key=lambda k: (grade_sort_key(k[0]), k[1]))
    return {class_label(*k): tally[k] for k in keys}


# ------------------------------- Bulk upload --------------------------------
def render_student_import(school_id: str, students: list):
    msg = st.session_state.pop("import_msg", None)
    if msg:
        st.success(msg)

    st.markdown("Upload your class list. Every learner is sorted into their grade **and stream** "
                "automatically - `7A`, `Grade 7 East`, `G7` or a separate *Stream* column all work. "
                "Phone numbers are converted to `+254…` format and duplicates are caught before saving.")
    template = pd.DataFrame({"Name": ["Jane Wanjiru", "John Otieno", "Mary Achieng"],
                             "Class": ["Grade 7", "7B", "Grade 8 East"], "Stream": ["A", "", ""],
                             "Admission No": ["1001", "1002", "1003"],
                             "Parent Name": ["Grace Wanjiru", "Peter Otieno", "Lucy Achieng"],
                             "Parent Phone": ["0712345678", "0723456789", "0734567890"]})
    st.download_button("⬇️ Download template (CSV)", template.to_csv(index=False).encode(),
                       "students_template.csv", "text/csv")

    up_key = f"stu_upload_{st.session_state.get('upl_n', 0)}"
    f = st.file_uploader("Student list (CSV or Excel)", type=["csv", "xlsx"], key=up_key)
    if not f:
        st.caption("The first row must be the column headings, e.g. Name, Class, Stream, Admission No, Parent Name, Parent Phone.")
        return
    raw = safe(lambda: read_upload(f, f"sheet_{up_key}"), "Could not read the file")
    if raw is None:
        return
    if raw.empty:
        st.error("The file has no rows.")
        return

    cols = list(raw.columns)
    det = detect_columns(cols)
    st.markdown("##### 1 · Match columns")
    mc = st.columns(6)

    def pick(i, label, key):
        idx = cols.index(det[key]) + 1 if det.get(key) in cols else 0
        return mc[i].selectbox(label, [NO_COL] + cols, index=idx, key=f"map_{key}_{up_key}")

    name_col = pick(0, "Student name", "name")
    grade_col = pick(1, "Grade / Class", "grade")
    stream_col = pick(2, "Stream (optional)", "stream")
    adm_col = pick(3, "Admission no", "admission")
    parent_col = pick(4, "Parent name", "parent")
    phone_col = pick(5, "Parent phone", "phone")
    if name_col == NO_COL:
        st.error("Choose which column holds the student names.")
        return
    default_grade = st.selectbox(
        "Grade for rows that have no grade in the file", ["(leave blank)"] + school_grades(),
        key=f"defg_{up_key}")

    def col(c):
        return raw[c] if c != NO_COL else pd.Series([""] * len(raw))

    parsed = col(grade_col).map(split_grade_stream)
    grades = parsed.map(lambda p: p[0])
    stream_from_grade = parsed.map(lambda p: p[1])
    stream_col_vals = col(stream_col).map(normalize_stream)
    streams = stream_col_vals.where(stream_col_vals != "", stream_from_grade)
    if default_grade != "(leave blank)":
        grades = grades.where(grades != "", default_grade)
    prev = pd.DataFrame({
        "Import": True,
        "Name": col(name_col).map(tidy_name),
        "Grade": grades,
        "Stream": streams,
        "Admission No": col(adm_col).astype(str).str.strip().str.replace(r"\.0$", "", regex=True).replace("nan", ""),
        "Parent Name": col(parent_col).map(lambda v: tidy_name(v) if pd.notna(v) and str(v).strip() else ""),
        "Parent Phone": col(phone_col).map(normalize_phone),
    })
    allowed_g = set(school_grades())
    off_level = (prev["Grade"] != "") & ~prev["Grade"].isin(allowed_g)
    if off_level.any():
        prev.loc[off_level, "Import"] = False
        st.warning(f"{int(off_level.sum())} row(s) are for classes this school does not have "
                   f"({', '.join(sorted(set(prev.loc[off_level, 'Grade'])))}) and were unticked. "
                   f"This school's classes: {', '.join(grade_label(g) for g in school_grades())}.")

    st.markdown("##### 2 · Review and fix")
    extra = sorted({g for g in prev["Grade"] if g and g not in allowed_g})
    opts = [""] + school_grades() + extra
    sig = f"{f.name}_{f.size}_{name_col}_{grade_col}_{stream_col}_{adm_col}_{parent_col}_{phone_col}_{default_grade}"
    edited = st.data_editor(
        prev, key=f"stu_prev_{sig}", hide_index=True, use_container_width=True,
        height=min(420, 38 * (len(prev) + 1) + 3),
        column_config={
            "Import": st.column_config.CheckboxColumn("Import", width="small"),
            "Name": st.column_config.TextColumn("Name"),
            "Grade": st.column_config.SelectboxColumn("Grade", options=opts),
            "Stream": st.column_config.TextColumn("Stream"),
        })

    chosen = edited[edited["Import"]].copy()
    chosen["Name"] = chosen["Name"].fillna("").astype(str).str.strip()
    no_name = int((chosen["Name"] == "").sum())
    chosen = chosen[chosen["Name"] != ""]
    chosen["Grade"] = chosen["Grade"].fillna("")
    chosen["Stream"] = chosen["Stream"].map(normalize_stream)
    chosen["_key"] = list(zip(chosen["Name"].str.lower(), chosen["Grade"], chosen["Stream"]))
    existing = {(s["name"].strip().lower(), normalize_grade(s.get("grade")), normalize_stream(s.get("stream")))
                for s in students if s.get("name")}
    adm_have = {str(s.get("admission_no") or "").strip() for s in students} - {""}
    dup_file = chosen.duplicated("_key") | (chosen["Admission No"].ne("") & chosen.duplicated("Admission No"))
    in_system = chosen["_key"].isin(existing) | chosen["Admission No"].isin(adm_have)
    skip_existing = st.checkbox("Skip students already in the system (same name, grade and stream)", True)
    keep = ~dup_file
    if skip_existing:
        keep &= ~in_system
    ready = chosen[keep].drop(columns="_key")

    st.markdown("##### 3 · Summary")
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Ready to import", len(ready))
    m2.metric("Duplicates skipped", int(dup_file.sum() + ((in_system & ~dup_file).sum() if skip_existing else 0)))
    m3.metric("Missing name", no_name)
    m4.metric("No grade", int((ready["Grade"] == "").sum()))
    if len(ready):
        st.markdown(class_chips(_sorted_counts(zip(ready["Grade"], ready["Stream"]))), unsafe_allow_html=True)

    if st.button(f"✅ Import {len(ready)} students", type="primary", disabled=len(ready) == 0):
        records = [{"id": uuid.uuid4().hex[:10], "school_id": school_id, "name": r["Name"],
                    "grade": r["Grade"], "stream": r["Stream"], "admission_no": r["Admission No"],
                    "parent_name": r["Parent Name"], "phone": r["Parent Phone"]}
                   for r in ready.to_dict("records")]
        prog, done = st.progress(0.0), 0
        for i in range(0, len(records), 200):
            chunk = records[i:i + 200]
            if safe(lambda: sb.table("students").insert(chunk).execute(),
                    f"Import stopped after {done} students") is None:
                break
            done += len(chunk)
            prog.progress(done / len(records))
        if done:
            combos = {(r["grade"], r["stream"]) for r in records if r["grade"] and r["stream"]}
            if combos:   # register the classes/streams found in the file
                safe(lambda: sb.table("class_streams").upsert(
                    [{"school_id": school_id, "grade": g, "stream": s} for g, s in combos],
                    on_conflict="school_id,grade,stream").execute(), "Could not register streams")
            refresh()
        if done == len(records):
            st.session_state["import_msg"] = (
                f"Imported {done} students into {len(_sorted_counts(zip(ready['Grade'], ready['Stream'])))} class(es).")
            st.session_state["upl_n"] = st.session_state.get("upl_n", 0) + 1
            st.rerun()
        elif done:
            st.warning(f"Imported {done} of {len(records)}. Upload the file again - students "
                       "already added will be skipped.")


# ------------------------------- All students -------------------------------
def _students_list(school_id: str, students: list, class_streams: list):
    if not students:
        st.info("No students yet. Use **Bulk upload** to add a whole class list, or add one below.")
    else:
        df = pd.DataFrame(students)
        for c in ("grade", "stream", "phone", "admission_no", "parent_name"):
            if c not in df:
                df[c] = ""
            df[c] = df[c].fillna("")
        df["_o"] = df["grade"].map(lambda g: grade_sort_key(normalize_grade(g))[0])
        grades = sorted({g for g in df["grade"] if g}, key=lambda g: grade_sort_key(normalize_grade(g)))
        f1, f2, f3 = st.columns([1, 1, 2])
        pick_g = f1.selectbox("Grade", ["All grades"] + grades, key="stu_filter_g")
        stream_opts = (sorted({s for s in df[df["grade"] == pick_g]["stream"] if s})
                       if pick_g != "All grades" else sorted({s for s in df["stream"] if s}))
        pick_s = f2.selectbox("Stream", ["All streams"] + stream_opts, key="stu_filter_s")
        q = f3.text_input("Search by name, admission no or phone", key="stu_search")
        if pick_g != "All grades":
            df = df[df["grade"] == pick_g]
        if pick_s != "All streams":
            df = df[df["stream"] == pick_s]
        if q.strip():
            ql = q.strip().lower()
            df = df[df["name"].str.lower().str.contains(ql, na=False)
                    | df["phone"].str.contains(ql, na=False)
                    | df["admission_no"].astype(str).str.lower().str.contains(ql, na=False)]
        df = df.sort_values(["_o", "grade", "stream", "name"])
        st.caption(f"Showing {len(df)} of {len(students)} students")
        shown = df[["name", "admission_no", "grade", "stream", "parent_name", "phone"]].copy()
        shown["grade"] = shown["grade"].map(lambda g: grade_label(normalize_grade(g)) if g else "")
        shown.columns = ["Name", "Admission No", "Class", "Stream", "Parent name", "Parent phone"]
        st.dataframe(shown, use_container_width=True, hide_index=True)

    with st.expander("➕ Add one student"):
        grade = st.selectbox("Class (grade)", [""] + school_grades(), key="add1_grade", format_func=lambda g: grade_label(g) if g else "")
        with st.form("add_student", clear_on_submit=True):
            c1, c2 = st.columns(2)
            name = c1.text_input("Student name")
            stream = c2.selectbox("Stream", [""] + streams_for(grade, class_streams, students))
            adm = c1.text_input("Admission no")
            pname = c2.text_input("Parent name")
            phone = c1.text_input("Parent phone")
            if st.form_submit_button("Add student") and name.strip():
                res = safe(lambda: sb.table("students").insert({
                    "id": uuid.uuid4().hex[:10], "school_id": school_id, "name": tidy_name(name),
                    "grade": grade, "stream": stream, "admission_no": adm.strip(),
                    "parent_name": tidy_name(pname) if pname.strip() else "",
                    "phone": normalize_phone(phone),
                }).execute(), "Could not add student")
                if res is not None:
                    refresh()
                    st.rerun()

    if students:
        with st.expander("🗑️ Remove students"):
            label = {s["id"]: f"{s['name']} ({class_label(s.get('grade'), s.get('stream'))})" for s in students}
            gone = st.multiselect("Students to remove", list(label), format_func=lambda i: label[i])
            if gone and st.checkbox("Yes, remove them permanently", key="rm_ok") and st.button("Remove"):
                if safe(lambda: sb.table("students").delete().in_("id", gone).execute(),
                        "Could not remove students") is not None:
                    refresh()
                    st.rerun()


# ----------------------------- Classes & streams ----------------------------
def _students_classes(school_id: str, students: list, class_streams: list):
    # --- overview ---
    tally: dict = {}
    for s in students:
        k = ((s.get("grade") or "").strip(), (s.get("stream") or "").strip())
        tally[k] = tally.get(k, 0) + 1
    for r in class_streams:                      # streams created but still empty
        tally.setdefault((r["grade"], r["stream"]), 0)
    keys = sorted(tally, key=lambda k: (grade_sort_key(k[0]), k[1]))
    labels = {class_label(*k): k for k in keys}

    st.markdown("##### Your classes")
    if keys:
        st.markdown(class_chips({class_label(*k): tally[k] for k in keys}), unsafe_allow_html=True)
    else:
        st.info("No classes yet. Upload students or create a class below.")

    # --- create class + streams ---
    st.markdown("##### Add streams to a class")
    with st.form("new_class", clear_on_submit=True):
        c1, c2 = st.columns([1, 2])
        g = c1.selectbox("Grade", school_grades(), format_func=grade_label)
        txt = c2.text_input("Streams (comma separated)", placeholder="East, West, North   or   A, B, C")
        if st.form_submit_button("Create streams") and txt.strip():
            rows = [{"school_id": school_id, "grade": g, "stream": normalize_stream(x)}
                    for x in re.split(r"[,;\n]+", txt) if normalize_stream(x)]
            if rows and safe(lambda: sb.table("class_streams").upsert(
                    rows, on_conflict="school_id,grade,stream").execute(),
                    "Could not create streams") is not None:
                refresh()
                st.rerun()

    streamed = [lbl for lbl, k in labels.items() if k[0] and k[1]]
    if streamed:
        with st.expander("✏️ Rename or remove a stream"):
            pick = st.selectbox("Stream", streamed, key="rn_pick")
            gk, sk = labels[pick]
            new = st.text_input("New stream name", key="rn_new")
            r1, r2 = st.columns(2)
            if r1.button("Rename stream") and normalize_stream(new):
                nn = normalize_stream(new)
                ok = safe(lambda: sb.table("students").update({"stream": nn}).eq("school_id", school_id)
                          .eq("grade", gk).eq("stream", sk).execute(), "Could not rename") is not None
                ok = ok and safe(lambda: sb.table("class_streams").upsert(
                    [{"school_id": school_id, "grade": gk, "stream": nn}],
                    on_conflict="school_id,grade,stream").execute(), "Could not rename") is not None
                if ok:
                    safe(lambda: sb.table("class_streams").delete().eq("school_id", school_id)
                         .eq("grade", gk).eq("stream", sk).execute(), "Could not clean old stream")
                    refresh()
                    st.rerun()
            if r2.button("Remove stream (only if empty)"):
                if tally.get((gk, sk), 0) > 0:
                    st.error("This stream still has students - move them first.")
                elif safe(lambda: sb.table("class_streams").delete().eq("school_id", school_id)
                          .eq("grade", gk).eq("stream", sk).execute(), "Could not remove") is not None:
                    refresh()
                    st.rerun()

    if not students:
        return

    # --- move / promote ---
    st.markdown("##### Move or promote students")
    from_opts = ["All students"] + [lbl for lbl in labels if tally[labels[lbl]] > 0]
    src = st.selectbox("From class", from_opts, key="mv_from")
    pool = [s for s in students if src == "All students"
            or class_label(s.get("grade"), s.get("stream")) == src]
    name_of = {s["id"]: f"{s['name']} ({class_label(s.get('grade'), s.get('stream'))})" for s in pool}
    everyone = st.checkbox(f"Move everyone in this selection ({len(pool)})", key="mv_all")
    ids = list(name_of) if everyone else st.multiselect("Students", list(name_of),
                                                         format_func=lambda i: name_of[i], key="mv_ids")
    t1, t2 = st.columns(2)
    tg = t1.selectbox("Move to grade", school_grades(), key="mv_g", format_func=grade_label)
    ts = t2.selectbox("Stream", [""] + streams_for(tg, class_streams, students), key="mv_s")
    if st.button(f"Move {len(ids)} student(s) to {class_label(tg, ts)}", disabled=not ids):
        if safe(lambda: sb.table("students").update({"grade": tg, "stream": ts}).in_("id", ids).execute(),
                "Could not move students") is not None:
            refresh()
            st.rerun()

    # --- tidy existing ---
    st.markdown("##### Tidy existing class names")
    changes = []
    for s in students:
        g0, s0 = (s.get("grade") or "").strip(), (s.get("stream") or "").strip()
        g1, s1 = split_grade_stream(g0)
        s1 = normalize_stream(s0) or s1
        if (g1, s1) != (g0, s0):
            changes.append((s["id"], s["name"], class_label(g0, s0), class_label(g1, s1), g1, s1))
    if not changes:
        st.success("All class names are already in the standard format.")
    else:
        st.dataframe(pd.DataFrame(changes, columns=["id", "Student", "Current", "Standard", "g", "s"])
                     [["Student", "Current", "Standard"]], use_container_width=True, hide_index=True)
        if st.button(f"Standardise {len(changes)} student(s)"):
            by_new: dict = {}
            for sid, _, _, _, g1, s1 in changes:
                by_new.setdefault((g1, s1), []).append(sid)
            ok = True
            for (g1, s1), ids2 in by_new.items():
                ok &= safe(lambda: sb.table("students").update({"grade": g1, "stream": s1})
                           .in_("id", ids2).execute(), "Could not update") is not None
            combos = [{"school_id": school_id, "grade": g1, "stream": s1} for (g1, s1) in by_new if g1 and s1]
            if combos:
                safe(lambda: sb.table("class_streams").upsert(
                    combos, on_conflict="school_id,grade,stream").execute(), "Could not register streams")
            refresh()
            if ok:
                st.rerun()

    with st.expander("⚠️ Remove a whole class (e.g. to undo a wrong import)"):
        pick = st.selectbox("Class", list(labels), key="rm_class")
        gk, sk = labels[pick]
        n = tally.get((gk, sk), 0)
        st.warning(f"This permanently deletes {n} student(s) in '{pick}'.")
        if st.checkbox("I understand", key="rm_class_ok") and st.button(f"Delete {n} students"):
            q = (sb.table("students").delete().eq("school_id", school_id)
                 .eq("grade", gk).eq("stream", sk))
            if safe(lambda: q.execute(), "Could not delete class") is not None:
                refresh()
                st.rerun()


def render_students(school_id: str):
    students = load("students", school_id)
    class_streams = safe(lambda: load("class_streams", school_id), "Run schema_streams.sql first") or []
    tabs = st.tabs(["👩‍🎓 All students", "⬆️ Bulk upload", "🏷️ Classes & Streams"])
    with tabs[0]:
        _students_list(school_id, students, class_streams)
    with tabs[1]:
        render_student_import(school_id, students)
    with tabs[2]:
        _students_classes(school_id, students, class_streams)


# ---------------------------------- Dashboard --------------------------------
def render_dashboard(school_id: str):
    students = load("students", school_id)
    teachers = load("teachers", school_id)
    subjects = load("subjects", school_id)
    tasks = load("assessment_tasks", school_id)
    groups = load("project_groups", school_id)

    counts = _sorted_counts((normalize_grade(s.get("grade")), normalize_stream(s.get("stream")))
                            for s in students)
    n_classes = len([c for c in counts if c != "Unassigned"])

    cards = [("Students", len(students), "🎓", "blue"), ("Teachers", len(teachers), "👩‍🏫", "green"),
             ("Classes & streams", n_classes, "🏷️", "amber"), ("Assessment tasks", len(tasks), "📝", "violet")]
    for c, (label, val, icon, tone) in zip(st.columns(4), cards):
        c.markdown(stat_card(label, val, icon, tone), unsafe_allow_html=True)

    left, right = st.columns([3, 2])
    with left:
        st.markdown("#### Students per class")
        if not counts:
            st.info("No students yet - head to **Students → Bulk upload**.")
        else:
            mx = max(counts.values())
            rows = "".join(
                f'<div class="bar-row"><span class="bar-label">{html.escape(g)}</span>'
                f'<div class="bar-track"><div class="bar-fill" style="width:{n / mx * 100:.0f}%"></div></div>'
                f'<span class="bar-count">{n}</span></div>' for g, n in counts.items())
            st.markdown(f'<div class="panel">{rows}</div>', unsafe_allow_html=True)
    with right:
        st.markdown("#### Getting started")
        steps = [("Add students", bool(students)), ("Add subjects", bool(subjects)),
                 ("Create tasks", bool(tasks)),
                 ("Create KNEC project groups", bool(groups))]
        items = "".join(f'<div class="step {"done" if ok else ""}"><span>{"✓" if ok else "○"}</span>{t}</div>'
                        for t, ok in steps)
        st.markdown(f'<div class="panel">{items}</div>', unsafe_allow_html=True)


# ---------------------------------------------------------------------------
# Theme
# ---------------------------------------------------------------------------
st.markdown("""
<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap');
.stApp, .stApp p, .stApp label, .stApp h1, .stApp h2, .stApp h3, .stApp h4, .stApp input,
.stApp textarea, .stApp button, .stApp td, .stApp th { font-family: 'Inter', 'Segoe UI', sans-serif; }
.stApp { background: linear-gradient(180deg, #f4f7fb 0%, #eaf0fa 100%); }
#MainMenu, footer { visibility: hidden; }
.block-container { padding-top: 2rem; max-width: 1250px; }
h1, h2, h3, h4 { color: #1e3a5f; letter-spacing: -0.01em; }
h4 { margin-top: 1.2rem; }

/* Hero banner */
.hero { background: linear-gradient(120deg, #1d4ed8 0%, #4f46e5 55%, #7c3aed 100%);
        border-radius: 20px; padding: 28px 34px; margin-bottom: 18px;
        box-shadow: 0 12px 30px rgba(79, 70, 229, .25); }
.hero h1 { color: #fff; margin: 0; padding: 0; font-size: 2rem; font-weight: 800; }
.hero p { color: #dbe4ff; margin: 6px 0 0 0; font-size: 1rem; }
.hero.grading { background: linear-gradient(120deg, #0f766e 0%, #0d9488 55%, #14b8a6 100%);
                box-shadow: 0 12px 30px rgba(13, 148, 136, .25); }
.hero.grading p { color: #ccfbf1; }
.hero.knec { background: linear-gradient(120deg, #312e81 0%, #4338ca 55%, #6d28d9 100%); }
.badge { display: inline-block; background: #e0e7ff; color: #3730a3; padding: 5px 14px;
         border-radius: 999px; font-weight: 600; font-size: .85rem; margin-bottom: 12px; }

/* Stat cards */
.stat-card { display: flex; align-items: center; gap: 16px; background: #fff; border-radius: 16px;
             padding: 18px 20px; border: 1px solid #e3e8f2; box-shadow: 0 4px 14px rgba(30, 58, 95, .06);
             border-left: 6px solid var(--tone); margin-bottom: 14px; }
.stat-card.blue { --tone: #2563eb; } .stat-card.green { --tone: #16a34a; }
.stat-card.amber { --tone: #f59e0b; } .stat-card.violet { --tone: #7c3aed; }
.stat-icon { font-size: 1.8rem; background: #f1f5ff; border-radius: 12px; width: 52px; height: 52px;
             display: flex; align-items: center; justify-content: center; }
.stat-value { font-size: 1.9rem; font-weight: 800; color: #1e3a5f; line-height: 1.1; }
.stat-label { color: #64748b; font-size: .85rem; font-weight: 500; }

/* Panels, bars, chips, steps */
.panel { background: #fff; border-radius: 16px; padding: 18px 20px; border: 1px solid #e3e8f2;
         box-shadow: 0 4px 14px rgba(30, 58, 95, .06); }
.bar-row { display: flex; align-items: center; gap: 12px; margin: 9px 0; }
.bar-label { width: 90px; font-weight: 600; color: #334155; font-size: .9rem; }
.bar-track { flex: 1; background: #eef2fb; border-radius: 999px; height: 14px; overflow: hidden; }
.bar-fill { height: 100%; border-radius: 999px; background: linear-gradient(90deg, #2563eb, #7c3aed); }
.bar-count { width: 36px; text-align: right; font-weight: 700; color: #1e3a5f; }
.chip-row { display: flex; flex-wrap: wrap; gap: 10px; margin: 8px 0 14px 0; }
.chip { background: #fff; border: 1px solid #dbe4ff; border-radius: 999px; padding: 6px 8px 6px 14px;
        display: inline-flex; gap: 10px; align-items: center; color: #1e3a5f; font-size: .9rem; }
.chip i { font-style: normal; background: #2563eb; color: #fff; border-radius: 999px;
          padding: 2px 10px; font-weight: 700; font-size: .8rem; }
.step { padding: 9px 0; color: #475569; font-weight: 500; border-bottom: 1px dashed #e3e8f2; }
.step:last-child { border-bottom: none; }
.step span { display: inline-block; width: 26px; height: 26px; line-height: 26px; text-align: center;
             border-radius: 50%; background: #e2e8f0; margin-right: 12px; font-weight: 700; }
.step.done { color: #166534; } .step.done span { background: #22c55e; color: #fff; }

/* Tabs */
.stTabs [data-baseweb="tab-list"] { gap: 6px; background: #fff; padding: 6px; border-radius: 14px;
        border: 1px solid #e3e8f2; box-shadow: 0 3px 10px rgba(30, 58, 95, .05); }
.stTabs [data-baseweb="tab"] { border-radius: 10px; padding: 8px 16px; height: auto; font-weight: 600; }
.stTabs [aria-selected="true"] { background: linear-gradient(120deg, #2563eb, #4f46e5); }
.stTabs [aria-selected="true"] p { color: #fff !important; }
.stTabs [data-baseweb="tab-highlight"], .stTabs [data-baseweb="tab-border"] { display: none; }

/* Buttons */
.stButton > button, .stFormSubmitButton > button, .stDownloadButton > button {
    background: linear-gradient(120deg, #2563eb, #4f46e5); color: #fff; border: none;
    border-radius: 10px; font-weight: 600; padding: .5rem 1.1rem;
    box-shadow: 0 4px 12px rgba(37, 99, 235, .25); transition: transform .12s, box-shadow .12s; }
.stButton > button:hover, .stFormSubmitButton > button:hover, .stDownloadButton > button:hover {
    transform: translateY(-1px); box-shadow: 0 8px 18px rgba(37, 99, 235, .35); color: #fff; }
.stButton > button:disabled { background: #cbd5e1; box-shadow: none; }

/* Cards: forms, expanders, metrics, tables, inputs */
div[data-testid="stForm"] { background: #fff; border-radius: 16px; border: 1px solid #e3e8f2;
                            padding: 18px 20px; box-shadow: 0 4px 14px rgba(30, 58, 95, .05); }
div[data-testid="stExpander"] { background: #fff; border-radius: 14px; border: 1px solid #e3e8f2; }
div[data-testid="stMetric"] { background: #fff; border-radius: 14px; border: 1px solid #e3e8f2;
                              padding: 12px 16px; box-shadow: 0 3px 10px rgba(30, 58, 95, .05); }
div[data-testid="stDataFrame"], div[data-testid="stDataEditor"] { border-radius: 14px; overflow: hidden;
        border: 1px solid #e3e8f2; box-shadow: 0 3px 10px rgba(30, 58, 95, .05); }
div[data-baseweb="input"], div[data-baseweb="select"] > div, div[data-baseweb="textarea"] { border-radius: 10px; }

/* Sidebar */
section[data-testid="stSidebar"] { background: linear-gradient(180deg, #0f2a4a 0%, #1e3a8a 100%); }
section[data-testid="stSidebar"] h3, section[data-testid="stSidebar"] p,
section[data-testid="stSidebar"] span, section[data-testid="stSidebar"] div { color: #e8eefc; }
section[data-testid="stSidebar"] .stButton > button { background: rgba(255,255,255,.14);
        box-shadow: none; border: 1px solid rgba(255,255,255,.25); }
/* Ranking podium */
.podium { display: flex; gap: 14px; flex-wrap: wrap; margin: 6px 0 16px 0; }
.pod { flex: 1; min-width: 190px; background: #fff; border-radius: 16px; padding: 16px 18px; text-align: center;
       border: 1px solid #e3e8f2; box-shadow: 0 4px 14px rgba(30, 58, 95, .08); }
.pod.p1 { background: linear-gradient(160deg, #fff7d6, #ffffff); border-color: #f5d76e; }
.pod.p2 { background: linear-gradient(160deg, #eef1f6, #ffffff); border-color: #cbd5e1; }
.pod.p3 { background: linear-gradient(160deg, #fdebdc, #ffffff); border-color: #e9b98e; }
.medal { font-size: 2rem; } .pod-name { font-weight: 700; color: #1e3a5f; margin-top: 4px; }
.pod-class { color: #64748b; font-size: .82rem; } .pod-score { font-size: 1.6rem; font-weight: 800; color: #2563eb; margin-top: 6px; }
/* Live class banner */
.live-banner { background: linear-gradient(120deg, #dcfce7, #f0fdf4); border: 1px solid #86efac; color: #166534;
               border-radius: 12px; padding: 10px 16px; margin-bottom: 10px; font-size: .95rem; }
.live-banner .dot { display: inline-block; width: 10px; height: 10px; border-radius: 50%; background: #22c55e;
                    margin-right: 10px; animation: pulse 1.4s infinite; }
@keyframes pulse { 0% { box-shadow: 0 0 0 0 rgba(34,197,94,.6); } 70% { box-shadow: 0 0 0 10px rgba(34,197,94,0); }
                   100% { box-shadow: 0 0 0 0 rgba(34,197,94,0); } }
div[data-testid="stVerticalBlockBorderWrapper"] { border-radius: 14px; }
/* Brand bar */
.topbar { display: flex; align-items: center; justify-content: space-between; gap: 14px; flex-wrap: wrap;
          background: #fff; border: 1px solid #e3e8f2; border-radius: 18px; padding: 12px 20px; margin-bottom: 14px;
          box-shadow: 0 6px 20px rgba(30, 58, 95, .07); }
.brand { display: flex; align-items: center; gap: 14px; }
.brand-name { font-size: 1.6rem; font-weight: 800; letter-spacing: -.02em; line-height: 1.1;
              background: linear-gradient(110deg, #0891b2, #4f46e5 55%, #9333ea); -webkit-background-clip: text;
              background-clip: text; color: transparent; }
.brand-tag { color: #64748b; font-size: .85rem; margin-top: 2px; }
.datepill { background: linear-gradient(120deg, #eef2ff, #f5f3ff); border: 1px solid #dbe4ff; color: #3730a3;
            border-radius: 999px; padding: 8px 18px; font-weight: 700; font-size: .92rem; }
.datepill span { margin-left: 10px; color: #6366f1; font-weight: 600; }
.sidebrand { display: flex; align-items: center; gap: 10px; padding: 4px 0 10px 0; }
.sidebrand b { font-size: 1.25rem; color: #fff; letter-spacing: -.01em; }
.loginbrand { text-align: center; padding: 18px 0 6px 0; }
.loginbrand .brand-name { font-size: 2.6rem; } .loginbrand .brand-tag { font-size: 1rem; margin-top: 6px; }
/* Media library */
.mstrip{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin:4px 0 14px}
.mstat{border-radius:14px;padding:12px 14px;color:#fff;box-shadow:0 8px 20px rgba(15,23,42,.12)}
.mstat span{display:block;font-size:.78rem;opacity:.92}.mstat b{font-size:1.4rem;letter-spacing:-.01em}
.mstat-photo{background:linear-gradient(120deg,#db2777,#f472b6)}
.mstat-video{background:linear-gradient(120deg,#7c3aed,#a78bfa)}
.mstat-doc{background:linear-gradient(120deg,#2563eb,#38bdf8)}
.mstat-store{background:linear-gradient(120deg,#0f766e,#14b8a6)}
.kbadge{display:inline-block;color:#fff;border-radius:999px;padding:2px 10px;font-size:.72rem;font-weight:700;letter-spacing:.03em;vertical-align:middle}
.fmeta{color:#64748b;font-size:.82rem;margin:2px 0 6px}
div[data-testid="stVerticalBlockBorderWrapper"]:hover{box-shadow:0 10px 26px rgba(79,70,229,.10);transition:box-shadow .2s}
/* Admin landing: header, summary numbers and panel tiles */
.z-head{display:flex;justify-content:space-between;align-items:center;gap:16px;flex-wrap:wrap;
        background:linear-gradient(120deg,#1e1b4b,#312e81 55%,#4338ca);color:#fff;border-radius:22px;
        padding:24px 28px;box-shadow:0 18px 40px rgba(30,27,75,.25);margin-bottom:18px}
.z-eyebrow{font-size:.85rem;opacity:.8;letter-spacing:.04em;text-transform:uppercase}
.z-school{font-size:1.9rem;font-weight:800;letter-spacing:-.02em;line-height:1.15;margin-top:2px}
.z-sub{opacity:.85;font-size:.92rem;margin-top:4px}
.z-date{background:rgba(255,255,255,.14);border:1px solid rgba(255,255,255,.22);border-radius:999px;padding:8px 16px;font-weight:600;font-size:.9rem}
.z-kpis{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-bottom:22px}
.z-kpi{display:flex;align-items:center;gap:12px;background:#fff;border:1px solid #e5e7eb;border-radius:16px;padding:14px 16px;box-shadow:0 4px 14px rgba(15,23,42,.05)}
.z-kpi-ico{width:44px;height:44px;border-radius:12px;display:flex;align-items:center;justify-content:center;font-size:1.3rem}
.z-kpi-v{font-size:1.5rem;font-weight:800;color:#0f172a;line-height:1.1}
.z-kpi-l{font-size:.8rem;color:#64748b}
.z-sec{font-size:.8rem;font-weight:700;letter-spacing:.08em;text-transform:uppercase;color:#64748b;margin:4px 0 10px}
.z-tile{background:#fff;border:1px solid #e5e7eb;border-radius:20px;padding:20px 20px 16px;min-height:208px;
        box-shadow:0 6px 18px rgba(15,23,42,.06);position:relative;overflow:hidden;margin-bottom:8px;transition:transform .18s, box-shadow .18s}
.z-tile::before{content:"";position:absolute;left:0;top:0;right:0;height:5px;background:var(--c)}
.z-tile:hover{transform:translateY(-3px);box-shadow:0 16px 32px rgba(15,23,42,.12)}
.z-tile-top{display:flex;justify-content:space-between;align-items:center}
.z-tile-ico{width:52px;height:52px;border-radius:14px;background:color-mix(in srgb,var(--c) 14%,#fff);display:flex;align-items:center;justify-content:center;font-size:1.6rem}
.z-tile-arrow{color:var(--c);font-size:1.3rem;font-weight:700}
.z-tile h3{margin:14px 0 6px;font-size:1.12rem;color:#0f172a;font-weight:800}
.z-tile p{margin:0;color:#64748b;font-size:.88rem;line-height:1.45}
.z-stat{display:inline-block;margin-top:12px;background:color-mix(in srgb,var(--c) 12%,#fff);color:var(--c);border-radius:999px;padding:4px 12px;font-size:.8rem;font-weight:700}
@media (max-width: 900px){ .z-kpis{grid-template-columns:repeat(2,1fr)} }
/* Logos and buttons */
.cbe-badge{display:inline-flex;align-items:center;justify-content:center;border-radius:12px;
           background:linear-gradient(135deg,#0d9488,#2563eb);color:#fff;font-weight:900;letter-spacing:.04em;
           box-shadow:0 4px 10px rgba(37,99,235,.3)}
.z-tile-ico img{border-radius:6px}
.panel-crumb{display:flex;align-items:center;gap:12px}
.stButton > button{border-radius:12px !important;background:linear-gradient(120deg,#4338ca,#7c3aed) !important;
                   color:#fff !important;border:0 !important;font-weight:700 !important;letter-spacing:.01em;
                   padding:.6rem 1.1rem !important;box-shadow:0 6px 16px rgba(67,56,202,.28) !important;
                   transition:transform .15s ease, box-shadow .15s ease !important}
.stButton > button:hover{transform:translateY(-2px);box-shadow:0 12px 24px rgba(67,56,202,.36) !important}
.stButton > button:active{transform:translateY(0)}
.stButton > button:disabled{background:#cbd5e1 !important;box-shadow:none !important}
.stDownloadButton > button{border-radius:12px !important;font-weight:700 !important}
.stTabs [data-baseweb="tab-list"]{gap:6px;flex-wrap:wrap;border-bottom:none}
.stTabs [data-baseweb="tab"]{border-radius:999px;padding:8px 16px;background:#f1f5f9;height:auto}
.stTabs [aria-selected="true"]{background:linear-gradient(120deg,#eef2ff,#f5f3ff) !important;color:#4338ca !important;box-shadow:inset 0 0 0 1px #c7d2fe}
.stTabs [data-baseweb="tab-highlight"]{display:none}
</style>
""", unsafe_allow_html=True)

# ---------------------------------------------------------------------------
# Brand, class levels, teacher roles & permissions, analysis
# (database changes: schema_teachers.sql)
# ---------------------------------------------------------------------------
APP_NAME = "ElimuPulse"
APP_TAGLINE = "Learning, measured. Every school, every learner."

# Classes are divided by level. Senior = Grade 10, Grade 11 and Form Four.
SCHOOL_LEVELS = {"Primary": [f"Grade {n}" for n in range(1, 7)],
                 "JSS": [f"Grade {n}" for n in range(7, 10)],
                 "Senior": ["Grade 10", "Grade 11", "Form 4"]}
SCHOOL_LEVEL_TXT = {"Primary": "Grades 1-6", "JSS": "Grades 7-9", "Senior": "Grade 10, Grade 11, Form Four"}
_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4}

TEACHER_ROLES = {
    "Subject Teacher": "Enters marks and sees analysis for the subjects and classes assigned to them.",
    "Class Teacher": "Sees every subject's results for their own class and is the only one who can amend marks after a subject teacher confirms them.",
    "Head of Department": "Enters marks and sees analysis for their subjects across all classes.",
    "Exams Officer": "Enters and corrects marks for every subject and class; sees all analysis.",
    "Deputy Principal": "Sees all analysis and rankings across the school (view only).",
}


def grade_label(g: str) -> str:
    return "Form Four" if g == "Form 4" else g


def level_of_grade(g: str) -> str:
    return next((k for k, v in SCHOOL_LEVELS.items() if g in v), "")


def logo_svg(size: int = 44, uid: str = "a") -> str:
    """The ElimuPulse mark: a hexagon holding an open book with a pulse line running across its pages."""
    return (f'<svg width="{size}" height="{size}" viewBox="0 0 64 64" xmlns="http://www.w3.org/2000/svg">'
            f'<defs><linearGradient id="lg{uid}" x1="0" y1="0" x2="1" y2="1">'
            '<stop offset="0" stop-color="#22d3ee"/><stop offset=".55" stop-color="#4f46e5"/>'
            '<stop offset="1" stop-color="#9333ea"/></linearGradient></defs>'
            f'<path d="M32 3 L56 17 V47 L32 61 L8 47 V17 Z" fill="url(#lg{uid})"/>'
            '<path d="M32 46 C26 42 18 42 13 44 V25 C18 23 26 23 32 27 C38 23 46 23 51 25 V44 C46 42 38 42 32 46Z" '
            'fill="#fff" fill-opacity=".96"/><path d="M32 27 V46" stroke="#a5b4fc" stroke-width="1.4"/>'
            '<polyline points="16,35 24,35 27,29 31,41 35,25 39,35 48,35" fill="none" stroke="#4f46e5" '
            'stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/>'
            '<path d="M47 9 l1.6 3.6 3.6 1.6 -3.6 1.6 -1.6 3.6 -1.6 -3.6 -3.6 -1.6 3.6 -1.6z" fill="#fde68a"/></svg>')


def today_text() -> str:
    n = datetime.now(EAT)
    return n.strftime("%A, %d %B %Y").replace(" 0", " ")


def topbar(subtitle: str = ""):
    n = datetime.now(EAT)
    st.markdown(
        f'<div class="topbar"><div class="brand">{logo_svg(46, "t")}<div><div class="brand-name">'
        f'{APP_NAME}</div><div class="brand-tag">{html.escape(subtitle or APP_TAGLINE)}</div></div></div>'
        f'<div class="datepill">📅 {today_text()}<span>{n.strftime("%H:%M")} EAT</span></div></div>',
        unsafe_allow_html=True)


# ----------------------------- teacher permissions ---------------------------
def _rule_ok(rules, sub, grade, stream=None) -> bool:
    """rules = [(subject_id|None, grade|None, stream|None)]; None matches anything.
    stream=None asks 'is this allowed for at least some stream?'."""
    if rules is None:
        return True
    for rs, rg, rt in rules:
        if rs not in (None, sub) or rg not in (None, grade):
            continue
        if stream is None or rt in (None, stream):
            return True
    return False


def _rule_full(rules, sub, grade) -> bool:
    """True when some rule covers every stream of this subject and grade."""
    return rules is None or any(rs in (None, sub) and rg in (None, grade) and rt is None for rs, rg, rt in rules)


def teacher_rules(teacher: dict, assigns: list):
    """-> (edit_rules, view_rules, all_view). Roles decide what the assignments mean."""
    roles = {r.strip() for r in (teacher.get("roles") or "Subject Teacher").split(",") if r.strip()}
    edit, view = [], []
    if "Exams Officer" in roles:
        edit.append((None, None, None))
    for a in assigns:
        sub, g, t = a.get("subject_id") or None, a.get("grade") or None, a.get("stream") or None
        if a["kind"] == "subject":
            if "Head of Department" in roles:
                edit.append((sub, None, None))
            if "Subject Teacher" in roles or not roles - {"Class Teacher"}:
                edit.append((sub, g, t))
        elif a["kind"] == "class" and "Class Teacher" in roles:
            view.append((None, g, t))
    view = edit + view
    all_view = bool({"Exams Officer", "Deputy Principal"} & roles)
    if all_view:
        view = [(None, None, None)]
    return edit, view, all_view


# --------------------------- admin: teachers & roles -------------------------
def _assign_df(assigns, teachers, subj):
    tn = {t["id"]: t["name"] for t in teachers}
    return pd.DataFrame([{"id": a["id"], "Teacher": tn.get(a["teacher_id"], "?"),
                          "Type": "Class teacher" if a["kind"] == "class" else "Subject",
                          "Subject": subj.get(a.get("subject_id"), "") if a["kind"] == "subject" else "",
                          "Class": f"{grade_label(a.get('grade') or '')} {a.get('stream') or ''}".strip() or "All classes"}
                         for a in assigns])


@fragment
def render_teachers_admin(school_id: str, school: dict):
    subjects = load("subjects", school_id)
    students = load("students", school_id)
    subj = {s["id"]: s["name"] for s in subjects}
    teachers = load_ok("teachers", school_id, "Could not load teachers")
    assigns = load_ok("teacher_assignments", school_id,
                      "Run schema_teachers.sql in Supabase first - teacher assignments are not set up yet")
    users = load_ok("users", school_id, "Could not load logins")
    login_of = {u["teacher_id"]: u["username"] for u in users if u.get("teacher_id")}
    msg = st.session_state.pop("tch_msg", None)
    if msg:
        st.success(msg)
    st.markdown("##### Roles")
    st.caption(" · ".join(f"**{k}** - {v}" for k, v in TEACHER_ROLES.items()))
    t_add, t_roles, t_assign, t_login = st.tabs(["➕ Add teacher", "🎭 Roles", "🧭 Subjects & classes", "🔑 Logins"])

    cstreams = load_ok("class_streams", school_id, "Could not load streams")

    def streams_of(grades_):
        out = set()
        for g_ in grades_:
            out |= set(streams_for(g_, cstreams, [dict(x, grade=normalize_grade(x.get("grade"))) for x in students]))
        return sorted(out)

    with t_add:
        n_t = st.session_state.get("tch_n", 0)
        with st.expander("➕ Add subjects (type several, comma-separated)", expanded=not subj):
            new_subj = st.text_input("Subjects", key=f"at_newsub_{n_t}", placeholder="Mathematics, English, Kiswahili")
            if st.button("Add subjects", key=f"at_newsub_go_{n_t}"):
                have_n = {v.strip().lower() for v in subj.values()}
                names = [x.strip() for x in new_subj.split(",") if x.strip() and x.strip().lower() not in have_n]
                if names and safe(lambda: sb.table("subjects").insert(
                        [{"school_id": school_id, "name": x} for x in dict.fromkeys(names)]).execute(),
                        "Could not add subjects") is not None:
                    refresh()
                    st.session_state["tch_msg"] = f"Added {len(names)} subject(s)."
                    st.rerun()
        c1, c2 = st.columns(2)
        name = c1.text_input("Teacher's name", key=f"at_name_{n_t}")
        subs_t = c2.multiselect("Subject(s) they teach", list(subj), format_func=lambda i: subj[i], key=f"at_subs_{n_t}")
        c3, c4 = st.columns(2)
        gr_t = c3.multiselect("Class(es) they teach it in", school_grades(), format_func=grade_label, key=f"at_gr_{n_t}")
        st_t = c4.multiselect("Stream(s)", ["All streams"] + streams_of(gr_t), default=["All streams"],
                              key=f"at_st_{n_t}_{len(gr_t)}",
                              help="Pick the streams (e.g. A, C) this teacher teaches these subjects in, or All streams.")
        roles = st.multiselect("Designated roles in the school", list(TEACHER_ROLES), default=["Subject Teacher"],
                               key=f"at_roles_{n_t}")
        c5, c6 = st.columns(2)
        uname = c5.text_input("Login username (optional)", key=f"at_un_{n_t}")
        pwd = c6.text_input("Password (optional)", type="password", key=f"at_pw_{n_t}")
        pick_st = [""] if (not st_t or "All streams" in st_t) else list(st_t)
        n_rows = len(subs_t) * len(gr_t) * len(pick_st)
        if subs_t and gr_t:
            st.caption(f"This will set {n_rows} teaching assignment(s): each subject in each class, "
                       f"for {'all streams' if pick_st == [''] else 'streams ' + ', '.join(pick_st)}.")
        go = st.button("Add teacher", type="primary", key=f"at_go_{n_t}")
        if go and not name.strip():
            st.warning("Type the teacher's name first.")
        if go and uname.strip() and len(pwd) < 6:
            st.warning("Password must be at least 6 characters.")
            go = False
        if go and name.strip():
            tid = str(uuid.uuid4())[:8]
            ok = safe(lambda: sb.table("teachers").insert({
                "id": tid, "school_id": school_id, "name": name.strip(),
                "subject": ", ".join(subj[i] for i in subs_t), "roles": ",".join(roles or ["Subject Teacher"])}).execute(),
                "Could not add the teacher (has schema_teachers.sql been run?)")
            if ok is not None and uname.strip() and pwd:
                safe(lambda: sb.table("users").insert({
                    "username": uname.strip(), "password_hash": hash_password(pwd), "role": "Teacher",
                    "school_id": school_id, "teacher_id": tid}).execute(),
                    "Teacher saved, but the login could not be created (username may already exist)")
            if ok is not None and n_rows:
                safe(lambda: sb.table("teacher_assignments").insert(
                    [{"school_id": school_id, "teacher_id": tid, "kind": "subject", "subject_id": sid,
                      "grade": g_, "stream": s_} for sid in subs_t for g_ in gr_t for s_ in pick_st]).execute(),
                    "Teacher saved, but the subject assignments could not be saved")
            if ok is not None:
                refresh()
                st.session_state["tch_n"] = n_t + 1
                st.session_state["tch_msg"] = f"Added {name.strip()}."
                st.rerun()

    if not teachers:
        for t in (t_roles, t_assign, t_login):
            with t:
                st.info("Add a teacher first.")
        return
    tmap = {t["id"]: t for t in teachers}

    with t_roles:
        rows = pd.DataFrame([{"id": t["id"], "Teacher": t["name"], "Subject(s)": t.get("subject") or "",
                              "Roles": (t.get("roles") or "Subject Teacher").replace(",", ", "),
                              "Login": login_of.get(t["id"], "-")} for t in teachers])
        pick = st.selectbox("Teacher", list(tmap), format_func=lambda i: tmap[i]["name"], key="tr_pick")
        cur = [r for r in (tmap[pick].get("roles") or "Subject Teacher").split(",") if r in TEACHER_ROLES]
        new = st.multiselect("Roles for this teacher", list(TEACHER_ROLES), default=cur, key=f"tr_roles_{pick}")
        cur_subs = [i for i in subj if subj[i] in (tmap[pick].get("subject") or "")]
        new_subs = st.multiselect("Subject(s) they teach", list(subj), default=cur_subs, key=f"tr_subs_{pick}",
                                  format_func=lambda i: subj[i])
        if st.button("💾 Save", key="tr_save") and new:
            if safe(lambda: sb.table("teachers").update({"roles": ",".join(new),
                                                          "subject": ", ".join(subj[i] for i in new_subs)})
                    .eq("id", pick).execute(), "Could not save") is not None:
                refresh()
                st.session_state["tch_msg"] = "Saved."
                st.rerun()
        st.dataframe(rows.drop(columns="id"), use_container_width=True, hide_index=True)

    with t_assign:
        pick = st.selectbox("Teacher", list(tmap), format_func=lambda i: tmap[i]["name"], key="ta_pick")
        kind = st.radio("Assign as", ["Subject teacher", "Class teacher"], horizontal=True, key="ta_kind")
        lvl = st.radio("Level", [school["level"]] if school.get("level") in SCHOOL_LEVELS else list(SCHOOL_LEVELS),
                       horizontal=True, key="ta_lvl", format_func=lambda x: f"{x} · {SCHOOL_LEVEL_TXT[x]}")
        c1, c2 = st.columns(2)
        gsel = c1.multiselect("Grades", SCHOOL_LEVELS[lvl], format_func=grade_label, key="ta_grades")
        sts = streams_of(gsel)
        stream_sel = c2.multiselect("Stream(s)", ["All streams"] + sts, default=["All streams"],
                                    key=f"ta_stream_{len(gsel)}")
        st_vals = [""] if (not stream_sel or "All streams" in stream_sel) else list(stream_sel)
        subs = []
        if kind == "Subject teacher":
            subs = st.multiselect("Subjects", list(subj), format_func=lambda i: subj[i], key="ta_subs")
        n_new = len(gsel) * len(st_vals) * (len(subs) if kind == "Subject teacher" else 1)
        if st.button(f"➕ Assign ({n_new})", disabled=not n_new, key="ta_go"):
            have = {(a["teacher_id"], a["kind"], a.get("subject_id") or "", a.get("grade") or "", a.get("stream") or "")
                    for a in assigns}
            rows = []
            for g in gsel:
                for st_val in st_vals:
                    for sid in (subs if kind == "Subject teacher" else [""]):
                        k = "subject" if kind == "Subject teacher" else "class"
                        if (pick, k, sid, g, st_val) not in have:
                            rows.append({"school_id": school_id, "teacher_id": pick, "kind": k,
                                         "subject_id": sid or None, "grade": g, "stream": st_val})
            if rows and safe(lambda: sb.table("teacher_assignments").insert(rows).execute(),
                             "Could not save the assignments") is not None:
                refresh()
                st.session_state["tch_msg"] = f"Saved {len(rows)} assignment(s)."
                st.rerun()
        adf = _assign_df(assigns, teachers, subj)
        if not adf.empty:
            st.markdown("##### Current assignments")
            shown = adf if st.checkbox("Show all teachers", key="ta_all") else adf[adf["Teacher"] == tmap[pick]["name"]]
            st.dataframe(shown.drop(columns="id"), use_container_width=True, hide_index=True)
            gone = st.multiselect("Remove assignments", list(shown["id"]), key="ta_rm", format_func=lambda i: " · ".join(
                str(x) for x in adf[adf["id"] == i].iloc[0][["Teacher", "Type", "Subject", "Class"]] if x))
            if gone and st.button("🗑️ Remove selected", key="ta_rm_go"):
                if safe(lambda: sb.table("teacher_assignments").delete().in_("id", gone).execute(),
                        "Could not remove") is not None:
                    refresh()
                    st.session_state["tch_msg"] = "Removed."
                    st.rerun()

    with t_login:
        pick = st.selectbox("Teacher", list(tmap), format_func=lambda i: tmap[i]["name"], key="tl_pick")
        have = login_of.get(pick)
        if have:
            st.info(f"Login username: **{have}**")
        with st.form(f"tl_form_{pick}"):
            u = st.text_input("Username", value=have or "")
            p = st.text_input("New password" if have else "Password", type="password")
            if st.form_submit_button("Save login") and u.strip() and (p or have):
                if have:
                    changes = {"username": u.strip()}
                    if p:
                        changes["password_hash"] = hash_password(p)
                    r = safe(lambda: sb.table("users").update(changes).eq("teacher_id", pick).execute(),
                             "Could not update the login (the username may already be taken)")
                else:
                    r = safe(lambda: sb.table("users").insert({
                        "username": u.strip(), "password_hash": hash_password(p), "role": "Teacher",
                        "school_id": school_id, "teacher_id": pick}).execute(), "Could not create the login")
                if r is not None:
                    refresh()
                    st.session_state["tch_msg"] = "Login saved."
                    st.rerun()
        with st.expander("Remove teacher"):
            if st.checkbox("I understand this also removes their login and assignments", key="tl_rm_ok") and \
                    st.button("Remove teacher", key="tl_rm"):
                safe(lambda: sb.table("teacher_assignments").delete().eq("teacher_id", pick).execute(), "Failed")
                safe(lambda: sb.table("users").delete().eq("teacher_id", pick).execute(), "Failed")
                safe(lambda: sb.table("teachers").delete().eq("id", pick).execute(), "Failed")
                refresh()
                st.rerun()


# ------------------------------ teacher portal -------------------------------
def render_teacher_portal(user: dict):
    school_id = user["school_id"]
    school = (sb.table("schools").select("*").eq("id", school_id).execute().data or [None])[0]
    tr = sb.table("teachers").select("*").eq("id", user.get("teacher_id") or "").execute().data
    if not school or not tr:
        st.error("This login is not linked to a teacher record. Ask your school admin.")
        st.stop()
    teacher = tr[0]
    st.session_state["school_level"] = school.get("level")
    assigns = safe(lambda: sb.table("teacher_assignments").select("*").eq("teacher_id", teacher["id"]).execute().data,
                   "Could not load your assignments") or []
    edit, view, all_view = teacher_rules(teacher, assigns)
    students, subjects = load("students", school_id), load("subjects", school_id)
    tasks = load("assessment_tasks", school_id)
    subj = {s["id"]: s["name"] for s in subjects}
    roles = [r for r in (teacher.get("roles") or "").split(",") if r]
    chips = "".join(f'<span class="chip"><b>{html.escape(r)}</b></span> ' for r in roles)
    st.markdown(f'<span class="badge">🏫 {html.escape(school["name"])}</span> {chips}', unsafe_allow_html=True)
    names = ["🏠 My classes", "📋 Mark sheets", "📈 Analysis", "🖨️ Report forms", "💻 Online classes"]
    if school.get("level") == "JSS":
        names.append("📑 KJSEA PDFs")
    tabs = st.tabs(names)
    if school.get("level") == "JSS":
        with tabs[5]:
            render_kjsea(school_id, subjects, user["username"], kp="kjt", edit=edit, view=view)
    with tabs[0]:
        st.markdown(f"### Welcome, {html.escape(teacher['name'])}")
        if not assigns and not all_view and not edit:
            st.info("The school admin has not assigned you any subjects or classes yet.")
        rows = _assign_df(assigns, [teacher], subj)
        if not rows.empty:
            st.dataframe(rows.drop(columns=["id", "Teacher"]), use_container_width=True, hide_index=True)
        st.caption("What your roles allow: " + " ".join(f"**{r}** - {TEACHER_ROLES.get(r, '')}" for r in roles))
    with tabs[1]:
        amend = [(None, a.get("grade") or None, a.get("stream") or None) for a in assigns
                 if a["kind"] == "class" and "Class Teacher" in roles]
        if not edit and not amend:
            st.info("Your roles do not include entering marks. Ask the admin to make you a Subject Teacher, "
                    "Head of Department or Exams Officer.")
        else:
            kind = st.radio("Assessment", ["Grading", "KNEC Project"], horizontal=True, key="tp_kind",
                            format_func=lambda x: "Class tasks, tests & exams" if x == "Grading" else "KNEC project")
            pool = [t for t in tasks if (t["task_type"] == "KNEC Project") == (kind == "KNEC Project")]
            _marksheet(school_id, students, subjects, pool, kind, "tp", rules=edit + amend, edit_rules=edit,
                       amend_rules=amend, level=school.get("level", ""))
    with tabs[2]:
        if not view:
            st.info("Nothing to analyse yet - you have no assigned subjects or classes.")
        else:
            render_analysis(school_id, school.get("level", ""), rules=view, all_view=all_view, kp="ta")
    with tabs[3]:
        render_report_forms(school_id, school, rules=view, kp="tr")
    with tabs[4]:
        render_online(school_id, school["name"], user["username"])


# -------------------------------- analysis -----------------------------------
def _analysis_frame(students, subjects, tasks, scores, rules):
    """One row per learner x subject x term/year with a percentage; filtered by what the viewer may see."""
    if not scores or not tasks:
        return pd.DataFrame()
    info = {s["id"]: s for s in students}
    sub = {s["id"]: s["name"] for s in subjects}
    tk = pd.DataFrame(tasks)[["id", "subject_id", "task_type", "term", "year", "max_marks"]].rename(columns={"id": "task_id"})
    m = pd.DataFrame(scores)[["task_id", "student_id", "marks"]].merge(tk, on="task_id")
    m = m[m["student_id"].isin(info)].copy()
    m["marks"], m["max_marks"] = m["marks"].astype(float), m["max_marks"].astype(float)
    g = m.groupby(["student_id", "subject_id", "term", "year", "task_type"]).agg(
        got=("marks", "sum"), out=("max_marks", "sum")).reset_index()
    g["pct"] = (g["got"] / g["out"] * 100).round(1)
    g["Subject"] = g["subject_id"].map(sub)
    g["Student"] = g["student_id"].map(lambda i: info[i]["name"])
    g["Grade"] = g["student_id"].map(lambda i: normalize_grade(info[i].get("grade")))
    g["Stream"] = g["student_id"].map(lambda i: normalize_stream(info[i].get("stream")))
    if rules is not None:
        g = g[[_rule_ok(rules, a, b, c) for a, b, c in zip(g["subject_id"], g["Grade"], g["Stream"])]]
    return g.dropna(subset=["Subject"])


def _level_counts(pcts, grade):
    return pd.Series([level_for(p, grade) for p in pcts]).value_counts()


def _meeting(pct, grade) -> bool:
    return level_for(pct, grade)[:2] in ("EE", "ME")


def render_analysis(school_id, school_level="", rules=None, all_view=True, kp="an"):
    students, subjects = load("students", school_id), load("subjects", school_id)
    tasks, scores = load("assessment_tasks", school_id), load("task_scores", school_id)
    teachers = [] if not all_view else (safe(lambda: sb.table("teachers").select("id,name").eq("school_id", school_id)
                .execute().data, "teachers") or [])
    assigns = [] if not all_view else (safe(lambda: sb.table("teacher_assignments").select("*").eq("school_id", school_id)
               .execute().data, "assignments") or [])
    frame = _analysis_frame(students, subjects, tasks, scores, rules)
    hero("📈 Performance Analysis", "Subjects, classes, streams, learners and trends - from the marks teachers enter", "grading")
    if frame.empty:
        st.info("No marks to analyse yet. Marks appear here as soon as teachers save them.")
        return
    c = st.columns([2, 1, 1, 1, 1])
    lvl_opts = [school_level] if school_level in SCHOOL_LEVELS else list(SCHOOL_LEVELS)
    lvl = c[0].radio("Class level", lvl_opts, horizontal=True, key=f"{kp}_lvl",
                     format_func=lambda x: f"{x} · {SCHOOL_LEVEL_TXT[x]}")
    grades = [g for g in SCHOOL_LEVELS[lvl] if (frame["Grade"] == g).any()]
    if not grades:
        st.info(f"No marks recorded for {lvl} classes yet.")
        return
    grade = c[1].selectbox("Grade", grades, key=f"{kp}_g", format_func=grade_label)
    sg = frame[frame["Grade"] == grade]
    stream = c[2].selectbox("Stream", ["All streams"] + sorted(s for s in sg["Stream"].unique() if s), key=f"{kp}_s")
    years = sorted(sg["year"].unique(), reverse=True)
    year = c[3].selectbox("Year", years, key=f"{kp}_y")
    terms = [t for t in TERMS if ((sg["year"] == year) & (sg["term"] == t)).any()]
    term = c[4].selectbox("Term", terms, key=f"{kp}_t", index=len(terms) - 1) if terms else None
    types = sorted(sg["task_type"].unique())
    pick_types = st.multiselect("Assessments included", types, default=types, key=f"{kp}_ty")
    base = sg[(sg["year"] == year) & sg["task_type"].isin(pick_types)]
    if stream != "All streams":
        base = base[base["Stream"] == stream]
    cur = base[base["term"] == term]
    if cur.empty:
        st.info("No marks for this selection.")
        return
    # one % per learner & subject across the chosen assessments
    ls = cur.groupby(["student_id", "Student", "Stream", "Subject", "subject_id"]).agg(
        got=("got", "sum"), out=("out", "sum")).reset_index()
    ls["pct"] = (ls["got"] / ls["out"] * 100).round(1)
    ls["Level"] = [level_for(p, grade) for p in ls["pct"]]
    ls["Meets"] = [_meeting(p, grade) for p in ls["pct"]]
    stu = ls.groupby(["student_id", "Student", "Stream"]).agg(avg=("pct", "mean"), n=("pct", "size")).reset_index()
    stu["avg"] = stu["avg"].round(1)
    stu["Level"] = [level_for(p, grade) for p in stu["avg"]]
    stu["Position"] = stu["avg"].rank(ascending=False, method="min").astype(int)

    k = st.columns(5)
    k[0].metric("Learners assessed", len(stu))
    k[1].metric("Mean score", f"{ls['pct'].mean():.1f}%")
    k[2].metric("Meeting expectation", f"{ls['Meets'].mean() * 100:.0f}% of results")
    k[3].metric("Top learner", f"{stu['avg'].max():g}%")
    k[4].metric("Needs support", int((~stu["Level"].str[:2].isin(["EE", "ME"])).sum()))

    t_over, t_sub, t_cls, t_lrn, t_trend, t_tch = st.tabs(
        ["🧭 Overview", "📚 Subjects", "🏫 Streams", "🎓 Learners", "📉 Trends", "👩‍🏫 Teachers"])

    sm = ls.groupby("Subject").agg(Learners=("pct", "size"), Mean=("pct", "mean"), Median=("pct", "median"),
                                   Spread=("pct", "std"), Highest=("pct", "max"), Lowest=("pct", "min"),
                                   Meeting=("Meets", "mean")).reset_index()
    sm["Meeting"] = (sm["Meeting"] * 100).round(0)
    for col in ("Mean", "Median", "Spread"):
        sm[col] = sm[col].round(1)
    sm["Spread"] = sm["Spread"].fillna(0)
    sm["Rank"] = sm["Mean"].rank(ascending=False, method="min").astype(int)
    sm["vs all subjects"] = (sm["Mean"] - ls["pct"].mean()).round(1)
    sm = sm.sort_values("Rank")

    with t_over:
        best, worst = sm.iloc[0], sm.iloc[-1]
        notes = [f"**{best['Subject']}** is the strongest subject ({best['Mean']:g}%), "
                 f"**{worst['Subject']}** the weakest ({worst['Mean']:g}%)."]
        wide = sm.sort_values("Spread").iloc[-1]
        if wide["Spread"] > 0:
            notes.append(f"Scores in **{wide['Subject']}** vary the most (spread {wide['Spread']:g} points) - "
                         "a sign that some learners need catch-up while others are ready to be stretched.")
        low_meet = sm.sort_values("Meeting").iloc[0]
        notes.append(f"Only **{low_meet['Meeting']:g}%** of learners meet expectation in **{low_meet['Subject']}**.")
        if stream == "All streams" and stu["Stream"].nunique() > 1:
            sa = stu.groupby("Stream")["avg"].mean().round(1).sort_values()
            notes.append(f"**{sa.index[-1]}** leads the streams ({sa.iloc[-1]:g}%), **{sa.index[0]}** is "
                         f"{sa.iloc[-1] - sa.iloc[0]:.1f} points behind.")
        risk = stu[~stu["Level"].str[:2].isin(["EE", "ME"])]
        notes.append(f"**{len(risk)}** learner(s) are below expectation overall and need support.")
        st.markdown("##### What stands out")
        for n_ in notes:
            st.markdown(f"- {n_}")
        st.markdown("##### Performance levels")
        lv = ls.groupby(["Subject", "Level"]).size().unstack(fill_value=0)
        order = [c_ for _, c_, _ in (LEVELS_8 if is_jss(grade) or grade.startswith("Form") else LEVELS) if c_ in lv.columns]
        st.bar_chart(lv[order])

    with t_sub:
        st.dataframe(sm[["Rank", "Subject", "Learners", "Mean", "vs all subjects", "Median", "Highest", "Lowest",
                         "Spread", "Meeting"]], use_container_width=True, hide_index=True, column_config={
            "Mean": st.column_config.ProgressColumn("Mean %", min_value=0, max_value=100, format="%.1f"),
            "Meeting": st.column_config.ProgressColumn("Meeting expectation %", min_value=0, max_value=100, format="%.0f"),
            "vs all subjects": st.column_config.NumberColumn("vs average", format="%+.1f")})
        st.bar_chart(sm.set_index("Subject")["Mean"])
        st.caption("Spread = standard deviation of learner scores. 'Meeting' = learners at ME or EE level.")

    with t_cls:
        if stu["Stream"].nunique() < 2 and stream != "All streams":
            st.info("Pick 'All streams' to compare streams.")
        piv = ls.pivot_table(index="Subject", columns="Stream", values="pct", aggfunc="mean").round(1)
        if piv.shape[1] > 1:
            piv["Gap"] = (piv.max(axis=1) - piv.min(axis=1)).round(1)
            st.markdown("##### Mean % by subject and stream")
            st.dataframe(piv.reset_index(), use_container_width=True, hide_index=True)
            st.bar_chart(piv.drop(columns="Gap"))
            st.caption("Gap = highest stream minus lowest stream in that subject.")
        else:
            st.info("This class has one stream (or marks exist for one only).")
        cs = stu.groupby("Stream").agg(Learners=("avg", "size"), Mean=("avg", "mean"), Top=("avg", "max")).round(1).reset_index()
        st.dataframe(cs, use_container_width=True, hide_index=True)

    with t_lrn:
        wide_df = ls.pivot_table(index=["student_id", "Student", "Stream"], columns="Subject", values="pct").reset_index()
        board = wide_df.merge(stu[["student_id", "avg", "Level", "Position", "n"]], on="student_id").drop(columns="student_id")
        board = board.rename(columns={"avg": "Average %", "n": "Subjects"}).sort_values("Position")
        board.insert(0, "Pos", board.pop("Position").map(lambda p: f"{MEDALS.get(p, '')} {p}".strip()))
        st.dataframe(board, use_container_width=True, hide_index=True)
        fname, fdata, fmime = df_download(board, "Merit list", f"merit-list-{_slug(grade)}-{_slug(term)}-{year}")
        st.download_button("⬇️ Download merit list" + (" (Excel)" if fname.endswith(".xlsx") else " (CSV)"),
                           fdata, key=f"{kp}_dl", file_name=fname, mime=fmime)
        a, b = st.columns(2)
        a.markdown("##### 🌟 Top 10")
        a.dataframe(stu.sort_values("avg", ascending=False).head(10)[["Student", "Stream", "avg", "Level"]]
                    .rename(columns={"avg": "Average %"}), hide_index=True, use_container_width=True)
        weak = ls[~ls["Meets"]].groupby("Student")["Subject"].apply(lambda s: ", ".join(sorted(s)))
        sup = stu[~stu["Level"].str[:2].isin(["EE", "ME"])].copy()
        sup["Struggling in"] = sup["Student"].map(weak).fillna("")
        b.markdown("##### 🆘 Needs support")
        b.dataframe(sup.sort_values("avg").head(15)[["Student", "Stream", "avg", "Struggling in"]]
                    .rename(columns={"avg": "Average %"}), hide_index=True, use_container_width=True)

    with t_trend:
        tr = base.groupby(["Subject", "term"]).apply(lambda d: d["got"].sum() / d["out"].sum() * 100).unstack("term")
        tr = tr[[t for t in TERMS if t in tr.columns]].round(1)
        if tr.shape[1] < 2:
            st.info("Trends appear once two or more terms have marks.")
        else:
            st.markdown("##### Subject mean by term")
            st.line_chart(tr.T)
            st.dataframe(tr.reset_index(), use_container_width=True, hide_index=True)
            t1, t2 = st.columns(2)
            ta_ = t1.selectbox("From", list(tr.columns), key=f"{kp}_f")
            tb_ = t2.selectbox("To", list(tr.columns), index=len(tr.columns) - 1, key=f"{kp}_to")
            avg_t = base.groupby(["student_id", "Student", "term"]).apply(
                lambda d: d["got"].sum() / d["out"].sum() * 100).unstack("term")
            if ta_ != tb_ and {ta_, tb_} <= set(avg_t.columns):
                mv = avg_t[[ta_, tb_]].dropna()
                mv["Change"] = (mv[tb_] - mv[ta_]).round(1)
                mv = mv.reset_index().drop(columns="student_id").round(1)
                x, y = st.columns(2)
                x.markdown("##### 📈 Most improved")
                x.dataframe(mv.sort_values("Change", ascending=False).head(8), hide_index=True, use_container_width=True)
                y.markdown("##### 📉 Biggest drop")
                y.dataframe(mv.sort_values("Change").head(8), hide_index=True, use_container_width=True)

    with t_tch:
        if not all_view:
            st.info("Teacher comparison is visible to the admin, deputy principal and exams officer.")
        elif not assigns:
            st.info("Assign teachers to subjects and classes (Teachers tab) to see how each subject is doing.")
        else:
            tn = {t["id"]: t["name"] for t in teachers}
            rows = []
            for a in assigns:
                if a["kind"] != "subject" or a.get("grade") != grade:
                    continue
                d = ls[ls["subject_id"] == a["subject_id"]]
                if a.get("stream"):
                    d = d[d["Stream"] == a["stream"]]
                if d.empty:
                    continue
                rows.append({"Teacher": tn.get(a["teacher_id"], "?"), "Subject": d["Subject"].iloc[0],
                             "Class": f"{grade_label(grade)} {a.get('stream') or '(all)'}", "Learners": len(d),
                             "Mean %": round(d["pct"].mean(), 1), "Meeting %": round(d["Meets"].mean() * 100)})
            if rows:
                st.dataframe(pd.DataFrame(rows).sort_values("Mean %", ascending=False), hide_index=True,
                             use_container_width=True)
                st.caption("Use this to share good practice and spot where a subject needs extra support - "
                           "not to rank people on one set of marks.")
            else:
                st.info("No assigned teachers have marks for this class yet.")


# ------------------------------ printable report forms -----------------------
def _auto_comment(name, avg, level, change, strong, weak) -> str:
    first = (name or "The learner").split()[0].title()
    code = (level or "")[:2]
    s = {"EE": f"{first} has had an excellent term and is exceeding expectations.",
         "ME": f"{first} has done well this term and is meeting expectations.",
         "AE": f"{first} is approaching expectations and can improve with steady daily revision.",
         }.get(code, f"{first} is below expectations this term and needs close support and extra practice.")
    if change is not None and change >= 3:
        s += f" Good progress: up {change:.0f} points on last term."
    elif change is not None and change <= -3:
        s += f" Performance has dropped {abs(change):.0f} points since last term; let us work to recover it."
    if strong:
        s += f" Strongest in {strong}."
    if weak and code in ("AE", "BE"):
        s += f" Please give more attention to {weak}."
    return s


def _report_css() -> str:
    return """
*{box-sizing:border-box;-webkit-print-color-adjust:exact;print-color-adjust:exact}
body{font-family:Arial,Helvetica,sans-serif;color:#0f172a;margin:0;background:#e8edf5;font-size:12px}
.noprint{padding:10px 16px;background:#1e3a8a;color:#fff;position:sticky;top:0;z-index:5;display:flex;gap:14px;align-items:center}
.noprint button{background:#fff;color:#1e3a8a;border:0;border-radius:8px;padding:8px 16px;font-weight:700;cursor:pointer}
.sheet{width:190mm;min-height:272mm;margin:12px auto;background:#fff;padding:10mm;border:1px solid #cbd5e1;page-break-after:always}
.head{display:flex;align-items:center;gap:14px;border-bottom:3px solid #4f46e5;padding-bottom:8px}
.head h1{margin:0;font-size:20px;color:#1e3a8a}.head h2{margin:2px 0 0;font-size:13px;color:#475569;font-weight:600}
.head .meta{margin-left:auto;text-align:right;color:#475569;font-size:11px}
.box{display:grid;grid-template-columns:1fr 1fr;gap:4px 18px;margin:10px 0;padding:8px 10px;background:#f1f5ff;border-radius:8px}
.box b{color:#334155}
table{width:100%;border-collapse:collapse;margin-top:6px}
th{background:#1e3a8a;color:#fff;text-align:left;padding:6px 6px;font-size:11px}
td{border-bottom:1px solid #e2e8f0;padding:5px 6px;vertical-align:middle}
.bar{background:#e2e8f0;border-radius:4px;height:7px;width:80px;display:inline-block;margin-left:6px;vertical-align:middle}
.bar i{display:block;height:7px;border-radius:4px;background:linear-gradient(90deg,#22d3ee,#4f46e5)}
.sum{display:flex;gap:8px;margin:10px 0}
.sum div{flex:1;border:1px solid #c7d2fe;border-radius:8px;padding:6px 8px;text-align:center;background:#fafaff}
.sum span{display:block;color:#64748b;font-size:10px}.sum b{font-size:15px;color:#3730a3}
.cm{margin-top:8px;border:1px solid #cbd5e1;border-radius:8px;padding:7px 10px;min-height:42px}
.cm span{color:#64748b;font-size:10px;display:block;margin-bottom:2px}
.sig{display:flex;gap:18px;margin-top:22px}.sig div{flex:1;border-top:1px solid #475569;padding-top:3px;color:#475569;font-size:10px}
.legend{margin-top:8px;color:#64748b;font-size:9.5px}
@media print{.noprint{display:none}body{background:#fff}.sheet{margin:0;border:0;width:auto;min-height:auto;padding:0}
@page{size:A4;margin:12mm}.sheet:last-child{page-break-after:auto}}"""


def _report_sheet(school, term, year, d, legend, opens) -> str:
    e = html.escape
    rows = "".join(
        f'<tr><td>{e(r["Subject"])}</td><td>{r["got"]:g}/{r["out"]:g}</td>'
        f'<td>{r["pct"]:.0f}%<span class="bar"><i style="width:{min(100, max(0, r["pct"])):.0f}%"></i></span></td>'
        f'<td><b>{e(r["Level"])}</b></td><td>{int(r["sub_pos"])}/{int(r["sub_n"])}</td><td>{e(r["teacher"])}</td></tr>'
        for r in d["rows"])
    return f"""<div class="sheet"><div class="head">{logo_svg(54, d["uid"])}<div><h1>{e(school)}</h1>
<h2>Learner Progress Report · {e(term)} {year}</h2></div><div class="meta">Printed {today_text()}</div></div>
<div class="box"><div><b>Learner:</b> {e(d["name"])}</div><div><b>Admission No:</b> {e(d["adm"] or "-")}</div>
<div><b>Class:</b> {e(d["class"])}</div><div><b>Parent / Guardian:</b> {e(d["parent"] or "-")}</div>
<div><b>Subjects assessed:</b> {len(d["rows"])}</div><div><b>Parent phone:</b> {e(d["phone"] or "-")}</div></div>
<table><tr><th>Subject</th><th>Marks</th><th>Score</th><th>Level</th><th>Class pos.</th><th>Teacher</th></tr>{rows}</table>
<div class="sum"><div><span>Total marks</span><b>{d["got"]:g}/{d["out"]:g}</b></div>
<div><span>Average</span><b>{d["avg"]:.1f}%</b></div><div><span>Overall level</span><b>{e(d["level"])}</b></div>
<div><span>Stream position</span><b>{d["spos"]}/{d["sn"]}</b></div><div><span>Grade position</span><b>{d["gpos"]}/{d["gn"]}</b></div>
<div><span>Last term avg</span><b>{d["prev"]}</b></div></div>
<div class="cm"><span>Class teacher's comment{(" · " + e(d["ct"])) if d["ct"] else ""}</span>{e(d["comment"])}</div>
<div class="cm"><span>Head teacher's remark</span>{e(d["head"])}</div>
{f'<p style="margin:8px 0 0"><b>Next term opens:</b> {e(opens)}</p>' if opens else ''}
<div class="sig"><div>Class teacher's signature</div><div>Head teacher's signature &amp; stamp</div><div>Parent's signature</div></div>
<div class="legend">{e(legend)}</div></div>"""


def render_report_forms(school_id, school, rules=None, kp="rf"):
    import streamlit.components.v1 as comps
    students, subjects = load("students", school_id), load("subjects", school_id)
    tasks, scores = load("assessment_tasks", school_id), load("task_scores", school_id)
    hero("🖨️ Report Forms", "Print learner progress reports for a class or a single learner", "grading")
    allowed = None if rules is None else [r for r in rules if r[0] is None]
    if allowed is not None and not allowed:
        st.info("Report forms are printed by class teachers (their own class), the Exams Officer, "
                "the Deputy Principal and the school admin.")
        return
    full = _analysis_frame(students, subjects, tasks, scores, None)
    if full.empty:
        st.info("No marks yet - report forms appear once teachers save marks.")
        return
    level = school.get("level", "")
    grades = [g for g in (SCHOOL_LEVELS.get(level) or [x for v in SCHOOL_LEVELS.values() for x in v])
              if (full["Grade"] == g).any() and _rule_ok(allowed, "x", g)]
    if not grades:
        st.info("No marked classes are available to you yet.")
        return
    c = st.columns(5)
    grade = c[0].selectbox("Grade", grades, key=f"{kp}_g", format_func=grade_label)
    g_all = full[full["Grade"] == grade]
    streams = [s for s in sorted(x for x in g_all["Stream"].unique() if x) if _rule_ok(allowed, "x", grade, s)]
    sopts = (["All streams"] if _rule_full(allowed, "x", grade) else []) + streams
    stream = c[1].selectbox("Stream", sopts, key=f"{kp}_s")
    year = c[2].selectbox("Year", sorted(g_all["year"].unique(), reverse=True), key=f"{kp}_y")
    terms = [t for t in TERMS if ((g_all["year"] == year) & (g_all["term"] == t)).any()]
    term = c[3].selectbox("Term", terms, key=f"{kp}_t", index=len(terms) - 1)
    types = sorted(g_all["task_type"].unique())
    pick_types = c[4].multiselect("Assessments", types, default=types, key=f"{kp}_ty")
    g = g_all[(g_all["year"] == year) & g_all["task_type"].isin(pick_types)]
    cur = g[g["term"] == term]
    if cur.empty:
        st.info("No marks for this selection.")
        return

    def per_learner(df):
        x = df.groupby(["student_id", "Student", "Stream", "Subject", "subject_id"]).agg(
            got=("got", "sum"), out=("out", "sum")).reset_index()
        x["pct"] = x["got"] / x["out"] * 100
        return x

    ls = per_learner(cur)
    ls["Level"] = [level_for(p, grade) for p in ls["pct"]]
    ls["sub_pos"] = ls.groupby(["Subject", "Stream"])["pct"].rank(ascending=False, method="min")
    ls["sub_n"] = ls.groupby(["Subject", "Stream"])["pct"].transform("count")
    stu = ls.groupby(["student_id", "Student", "Stream"]).agg(avg=("pct", "mean"), got=("got", "sum"),
                                                              out=("out", "sum")).reset_index()
    stu["gpos"] = stu["avg"].rank(ascending=False, method="min").astype(int)
    stu["gn"] = len(stu)
    stu["spos"] = stu.groupby("Stream")["avg"].rank(ascending=False, method="min").astype(int)
    stu["sn"] = stu.groupby("Stream")["avg"].transform("count")
    before = [t for t in terms if TERMS.index(t) < TERMS.index(term)]
    prev = {}
    if before:
        pv = per_learner(g[g["term"] == before[-1]]).groupby("student_id")["pct"].mean()
        prev = pv.to_dict()

    roster = stu[[(stream == "All streams" or s == stream) and _rule_ok(allowed, "x", grade, s) for s in stu["Stream"]]]
    roster = roster.sort_values(["Stream", "Student"])
    if roster.empty:
        st.info("No learners with marks in this class.")
        return
    info = {s["id"]: s for s in students}
    tn = {t["id"]: t["name"] for t in (safe(lambda: sb.table("teachers").select("id,name").eq("school_id", school_id)
                                           .execute().data, "teachers") or [])}
    asg = safe(lambda: sb.table("teacher_assignments").select("*").eq("school_id", school_id).execute().data,
               "assignments") or []

    def teacher_for(sub_id, st_):
        names = [tn.get(a["teacher_id"], "") for a in asg if a["kind"] == "subject" and a.get("subject_id") == sub_id
                 and a.get("grade") in (grade, "", None) and a.get("stream") in (st_, "", None)]
        return ", ".join(sorted({n for n in names if n}))

    def class_teacher(st_):
        names = [tn.get(a["teacher_id"], "") for a in asg if a["kind"] == "class" and a.get("grade") == grade
                 and a.get("stream") in (st_, "", None)]
        return ", ".join(sorted({n for n in names if n}))

    scale = LEVELS_8 if is_jss(grade) else LEVELS
    legend = "Levels: " + " · ".join(f"{cd} {m} (≥{f}%)" for f, cd, m in scale)

    picked = st.multiselect("Learners to print (leave all selected for the whole class)",
                            list(roster["student_id"]), default=list(roster["student_id"]), key=f"{kp}_pick_{grade}_{stream}",
                            format_func=lambda i: f"{roster.set_index('student_id').loc[i, 'Student']}")
    drafts = {}
    for r in roster.itertuples():
        mine = ls[ls["student_id"] == r.student_id].sort_values("pct")
        change = (r.avg - prev[r.student_id]) if r.student_id in prev else None
        drafts[r.student_id] = _auto_comment(r.Student, r.avg, level_for(r.avg, grade), change,
                                             mine["Subject"].iloc[-1] if len(mine) > 1 else "",
                                             mine["Subject"].iloc[0] if len(mine) > 1 else "")
    ed = pd.DataFrame({"student_id": picked,
                       "Learner": [roster.set_index("student_id").loc[i, "Student"] for i in picked],
                       "Class teacher's comment (edit if you wish)": [drafts[i] for i in picked]})
    with st.expander("✍️ Review and edit comments", expanded=False):
        ed = st.data_editor(ed, hide_index=True, use_container_width=True, disabled=["student_id", "Learner"],
                            column_config={"student_id": None}, key=f"{kp}_cm_{grade}_{stream}_{term}_{year}_{len(picked)}")
    head = st.text_input("Head teacher's remark (printed on every form)", key=f"{kp}_head",
                         value="Keep up the effort and work closely with your teachers.")
    opens = ""
    if st.checkbox("Add the date next term opens", key=f"{kp}_op"):
        opens = st.date_input("Next term opens", key=f"{kp}_opd").strftime("%A, %d %B %Y").replace(" 0", " ")
    comments = dict(zip(ed["student_id"], ed.iloc[:, 2]))

    sheets = []
    for n, r in enumerate(roster[roster["student_id"].isin(picked)].itertuples()):
        s = info.get(r.student_id, {})
        rows = ls[ls["student_id"] == r.student_id].sort_values("Subject")
        sheets.append(_report_sheet(school["name"], term, year, {
            "uid": f"r{n}", "name": r.Student, "adm": s.get("admission_no") or "", "parent": s.get("parent_name") or "",
            "phone": s.get("phone") or "", "class": class_label(grade_label(grade), r.Stream), "ct": class_teacher(r.Stream),
            "rows": [{"Subject": x.Subject, "got": x.got, "out": x.out, "pct": x.pct, "Level": x.Level,
                      "sub_pos": x.sub_pos, "sub_n": x.sub_n, "teacher": teacher_for(x.subject_id, r.Stream)}
                     for x in rows.itertuples()],
            "got": r.got, "out": r.out, "avg": r.avg, "level": level_for(r.avg, grade), "spos": r.spos, "sn": r.sn,
            "gpos": r.gpos, "gn": r.gn, "prev": f"{prev[r.student_id]:.1f}%" if r.student_id in prev else "-",
            "comment": comments.get(r.student_id, drafts.get(r.student_id, "")), "head": head}, legend, opens))
    if not sheets:
        st.info("Select at least one learner.")
        return
    doc = (f"<html><head><meta charset='utf-8'><style>{_report_css()}</style></head><body>"
           f"<div class='noprint'><b>{len(sheets)} report form(s)</b>"
           f"<button onclick='window.print()'>🖨️ Print / Save as PDF</button>"
           f"<span>Tip: in the print window choose 'Save as PDF' to keep a copy.</span></div>{''.join(sheets)}</body></html>")
    st.download_button("⬇️ Download forms (open the file and press Ctrl+P)", doc.encode("utf-8"),
                       file_name=f"reports-{_slug(grade)}-{_slug(term)}-{year}.html", mime="text/html", key=f"{kp}_dl")
    comps.html(doc, height=860, scrolling=True)


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------
if "logged_in" not in st.session_state:
    st.session_state.logged_in = False
    st.session_state.user = None

# ---------------------------------------------------------------------------
# Accounts: edit / rename users, and usernames sent by email
# ---------------------------------------------------------------------------
def _cfg(key: str) -> str:
    try:
        v = st.secrets.get(key)
    except Exception:  # noqa: BLE001
        v = None
    return str(v or os.getenv(key, "") or "")


def send_email(to: str, subject: str, body: str):
    """-> error text, or '' when sent. Needs SMTP_HOST, SMTP_USER, SMTP_PASSWORD (SMTP_PORT, SMTP_FROM optional)."""
    import smtplib
    from email.message import EmailMessage
    host, user, pwd = _cfg("SMTP_HOST"), _cfg("SMTP_USER"), _cfg("SMTP_PASSWORD")
    if not (host and user and pwd):
        return "Email sending is not set up yet."
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, _cfg("SMTP_FROM") or user, to
    msg.set_content(body)
    try:
        with smtplib.SMTP(host, int(_cfg("SMTP_PORT") or 587), timeout=20) as s:
            s.starttls()
            s.login(user, pwd)
            s.send_message(msg)
        return ""
    except Exception as e:  # noqa: BLE001
        return f"Could not send the email: {str(e)[:160]}"


def send_usernames(email: str, school_name: str = "") -> list:
    """Emails the usernames of each active school registered with this address. The caller always shows the
    same reply, so nobody can use this to find out which addresses are registered. Returns any send errors."""
    em = email.strip().lower()
    schools = safe(lambda: sb.table("schools").select("id,name,active,contact_email").execute().data,
                   "Could not check schools") or []
    hits = [s for s in schools if s.get("active", True) is not False
            and (s.get("contact_email") or "").strip().lower() == em
            and (not school_name.strip() or school_name.strip().lower() in (s.get("name") or "").lower())]
    errors = []
    for s in hits:
        users = safe(lambda: sb.table("users").select("username,role,teacher_id").eq("school_id", s["id"])
                     .execute().data, "Could not load logins") or []
        names = "\n".join(f"  - {u['username']}  ({'Admin' if u['role'] == 'SchoolAdmin' else 'Teacher'})"
                          for u in users) or "  (no logins have been created yet)"
        body = (f"Hello,\n\nYou asked for the usernames for {s['name']} on {APP_NAME}.\n\n{names}\n\n"
                "Passwords are never sent by email. If you have forgotten yours, ask your school admin to reset it.\n\n"
                "If you did not ask for this, you can ignore this email.")
        err = send_email(email.strip(), f"{APP_NAME}: your usernames", body)
        if err:
            errors.append(err)
    return errors


def render_user_editor():
    """Owner: see every account, rename it, change its password or school, or delete it."""
    msg = st.session_state.pop("ue_msg", None)
    if msg:
        st.success(msg)
    users = safe(lambda: sb.table("users").select("username,role,school_id,teacher_id").execute().data,
                 "Could not load accounts") or []
    schools = safe(lambda: sb.table("schools").select("id,name").execute().data, "Could not load schools") or []
    sname = {s["id"]: s["name"] for s in schools}
    me = st.session_state.user["username"]
    if not users:
        st.info("No accounts yet.")
        return
    st.dataframe(pd.DataFrame([{"Username": u["username"], "Role": u["role"],
                                "School": sname.get(u.get("school_id"), "-"),
                                "Teacher login": "yes" if u.get("teacher_id") else ""} for u in users]),
                 use_container_width=True, hide_index=True)
    st.markdown("#### Edit an account")
    pick = st.selectbox("Account", [u["username"] for u in users], key="ue_pick")
    u = next(x for x in users if x["username"] == pick)
    if pick == me:
        st.caption("You are signed in as this account. After renaming it, sign in again with the new username.")
    with st.form(f"ue_form_{pick}"):
        new_name = st.text_input("Username", value=pick)
        new_pwd = st.text_input("New password (leave blank to keep the current one)", type="password")
        new_school = None
        if u["role"] == "SchoolAdmin" and sname:
            ids = list(sname)
            cur = u.get("school_id") if u.get("school_id") in sname else ids[0]
            new_school = st.selectbox("School", ids, index=ids.index(cur), format_func=lambda i: sname[i])
        if st.form_submit_button("💾 Save changes", type="primary"):
            nn = new_name.strip()
            if not nn:
                st.error("The username cannot be blank.")
            elif new_pwd and len(new_pwd) < 8:
                st.error("The password must be at least 8 characters.")
            elif nn != pick and safe(lambda: sb.table("users").select("username").eq("username", nn).execute().data,
                                     "Could not check the username"):
                st.error("That username is already taken.")
            else:
                changes = {"username": nn}
                if new_pwd:
                    changes["password_hash"] = hash_password(new_pwd)
                if new_school:
                    changes["school_id"] = new_school
                if safe(lambda: sb.table("users").update(changes).eq("username", pick).execute(),
                        "Could not save changes") is not None:
                    if pick == me:
                        st.session_state.user = {**st.session_state.user, "username": nn}
                    st.session_state["ue_msg"] = f"Saved changes to {nn}."
                    st.rerun()
    with st.expander("🗑️ Delete this account"):
        if pick == me:
            st.caption("You cannot delete the account you are signed in with.")
        elif st.checkbox(f"I understand {pick} will no longer be able to sign in", key=f"ud_ok_{pick}") \
                and st.button("Delete account", key=f"ud_{pick}"):
            if safe(lambda: sb.table("users").delete().eq("username", pick).execute(),
                    "Could not delete the account") is not None:
                st.session_state["ue_msg"] = f"Deleted {pick}."
                st.rerun()


# ---------------------------------------------------------------------------
# Admin landing: three panels (Grading, KNEC, Online). Screens are unchanged;
# the panels only decide which one is shown.
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# Logos for the panels. KNEC logo is embedded. Paste the CBE logo as a base64 PNG
# into CBE_LOGO_B64 (empty = a built-in "CBE" badge is shown instead).
# ---------------------------------------------------------------------------
KNEC_LOGO_B64 = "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"
CBE_LOGO_B64 = ""


def logo_html(kind: str, height: int = 44) -> str:
    if kind == "knec":
        return f'<img src="data:image/png;base64,{KNEC_LOGO_B64}" alt="KNEC" style="height:{height}px;width:auto">'
    if CBE_LOGO_B64:
        return f'<img src="data:image/png;base64,{CBE_LOGO_B64}" alt="CBE" style="height:{height}px;width:auto">'
    return (f'<span class="cbe-badge" style="width:{height}px;height:{height}px;'
            f'font-size:{int(height * 0.3)}px">CBE</span>')


PANEL_NAMES = {"grading": "Grading System", "knec": "KNEC Projects", "online": "Online Classes & Materials"}


def render_home_panels(school_id: str, school: dict):
    students = load("students", school_id)
    subjects = load("subjects", school_id)
    tasks = load("assessment_tasks", school_id)
    teachers = safe(lambda: sb.table("teachers").select("id").eq("school_id", school_id).execute().data,
                    "Could not load teachers") or []
    online_n = len(safe(lambda: sb.table("online_classes").select("id").eq("school_id", school_id).execute().data,
                        "Could not load online classes") or [])
    knec_n = sum(1 for t in tasks if t.get("task_type") == "KNEC Project")
    now = datetime.now(EAT)
    greet = "Good morning" if now.hour < 12 else "Good afternoon" if now.hour < 17 else "Good evening"

    st.markdown(
        f'<div class="z-head"><div><div class="z-eyebrow">{greet}</div>'
        f'<div class="z-school">{html.escape(school["name"])}</div>'
        f'<div class="z-sub">{html.escape(school.get("level") or "")} school · choose a panel to begin</div></div>'
        f'<div class="z-date">📅 {today_text()}</div></div>', unsafe_allow_html=True)

    kpis = [("👩‍🎓", "Learners", len(students), "#4f46e5"), ("👩‍🏫", "Teachers", len(teachers), "#0891b2"),
            ("📚", "Subjects", len(subjects), "#16a34a"), ("💻", "Classes scheduled", online_n, "#db2777")]
    st.markdown('<div class="z-kpis">' + "".join(
        f'<div class="z-kpi"><span class="z-kpi-ico" style="background:{c}1a;color:{c}">{i}</span>'
        f'<div><div class="z-kpi-v">{v}</div><div class="z-kpi-l">{l}</div></div></div>'
        for i, l, v, c in kpis) + "</div>", unsafe_allow_html=True)

    st.markdown('<div class="z-sec">Panels</div>', unsafe_allow_html=True)
    cards = [
        ("grading", logo_html("cbe"), "Grading System", "Mark sheets, subjects and tasks, results, report forms and rankings",
         f"{len(students)} learners · {len(subjects)} subjects", "#4f46e5", "Open Grading"),
        ("knec", logo_html("knec"), "KNEC Projects", "Project design, groups, portfolios and learner project results",
         f"{knec_n} project task(s)", "#0891b2", "Open KNEC Projects"),
        ("online", "💻", "Online Classes & Materials", "Schedule live classes and share revision materials",
         f"{online_n} class(es) scheduled", "#db2777", "Open Online & Materials"),
    ]
    cols = st.columns(3)
    for col, (key, icon, title, desc, stat, color, label) in zip(cols, cards):
        with col:
            st.markdown(
                f'<div class="z-tile" style="--c:{color}"><div class="z-tile-top">'
                f'<span class="z-tile-ico">{icon}</span><span class="z-tile-arrow">→</span></div>'
                f'<h3>{title}</h3><p>{desc}</p><span class="z-stat">{stat}</span></div>',
                unsafe_allow_html=True)
            if st.button(label, key=f"panel_{key}", use_container_width=True):
                st.session_state["panel"] = key
                st.rerun()


def render_class_categories(school_id: str, school: dict):
    """Shows the school's level and its classes (grades) with learner counts."""
    lvl = school.get("level") or ""
    students = load("students", school_id)
    counts = {grade_label(g): sum(1 for s in students if normalize_grade(s.get("grade")) == g)
              for g in SCHOOL_LEVELS.get(lvl, [])}
    st.markdown(f'<div class="cat-head"><span class="cat-level">{html.escape(lvl)}</span>'
                f'<span class="cat-range">{SCHOOL_LEVEL_TXT.get(lvl, "")}</span></div>', unsafe_allow_html=True)
    if counts:
        st.markdown(class_chips(counts), unsafe_allow_html=True)


def render_panel(key: str, school_id: str, school: dict, user: dict):
    c1, c2 = st.columns([1, 4])
    if c1.button("← All panels", key="panel_back"):
        st.session_state["panel"] = None
        st.rerun()
    crumb_logo = logo_html("knec" if key == "knec" else "cbe" if key == "grading" else "", 34) if key != "online" else ""
    c2.markdown(f'<div class="panel-crumb">{crumb_logo}<span>{PANEL_NAMES[key]}</span></div>', unsafe_allow_html=True)
    if key == "grading":
        render_class_categories(school_id, school)
        render_grades(school_id, school["level"])
    elif key == "knec":
        render_knec(school_id, school["level"])
    else:
        render_online(school_id, school["name"], user["username"])


if not st.session_state.logged_in:
    st.markdown(f'<div class="loginbrand">{logo_svg(92, "l")}<div class="brand-name">{APP_NAME}</div>'
                f'<div class="brand-tag">{APP_TAGLINE}</div>'
                f'<div class="datepill" style="display:inline-block;margin-top:14px">📅 {today_text()}</div></div>',
                unsafe_allow_html=True)
    st.markdown("### Sign in")
    _, col, _ = st.columns([1, 2, 1])
    with col:
        with st.form("login"):
            username = st.text_input("Username")
            password = st.text_input("Password", type="password")
            if st.form_submit_button("Login", use_container_width=True):
                res = sb.table("users").select("*").eq("username", username).execute()
                if not res.data or not verify_password(password, res.data[0]["password_hash"]):
                    st.error("Invalid credentials")
                else:
                    st.session_state.logged_in = True
                    st.session_state.user = res.data[0]
                    st.rerun()

    with st.expander("🔎 Forgot your username?"):
        st.caption("Enter the email your school registered with. We will send the usernames for that school to it.")
        with st.form("forgot_user"):
            f_school = st.text_input("School name (optional)")
            f_email = st.text_input("Registered email")
            if st.form_submit_button("Send my usernames") and f_email.strip():
                errs = send_usernames(f_email, f_school)
                if any("not set up" in e for e in errs):
                    st.warning("Email sending is not set up yet. Please contact the ElimuPulse team.")
                else:
                    st.success("If that email is registered with an active school, its usernames have been sent "
                               "to it. Check your inbox and spam folder.")

    st.markdown("---")
    st.subheader("Request to Register Your School")
    with st.form("school_request", clear_on_submit=True):
        c1, c2 = st.columns(2)
        school_name = c1.text_input("School Name")
        level = c2.selectbox("Level", ["Primary", "JSS", "Senior"])
        contact_name = c1.text_input("Your Name")
        contact_email = c2.text_input("Your Email")
        phone = st.text_input("Phone")
        message = st.text_area("Message")
        if st.form_submit_button("Submit Request"):
            if school_name and contact_name and contact_email:
                sb.table("registration_requests").insert({
                    "id": str(uuid.uuid4())[:8],
                    "school_name": school_name,
                    "level": level,
                    "contact_name": contact_name,
                    "contact_email": contact_email,
                    "phone": phone,
                    "message": message,
                    "status": "Pending",
                    "date": str(date.today())
                }).execute()
                st.success("Request submitted!")
                st.rerun()
            else:
                st.error("Required fields missing.")
    st.stop()

user = st.session_state.user
role = user["role"]
school_id = user.get("school_id")

with st.sidebar:
    st.markdown(f'<div class="sidebrand">{logo_svg(38, "s")}<b>{APP_NAME}</b></div>', unsafe_allow_html=True)
    st.markdown(f"### {user['username']}")
    st.caption(f"Role: **{role}**")
    if school_id:
        sch = sb.table("schools").select("name").eq("id", school_id).execute()
        if sch.data:
            st.caption(f"School: **{sch.data[0]['name']}**")
    if st.button("Logout", use_container_width=True):
        st.session_state.logged_in = False
        st.session_state.user = None
        st.rerun()

with st.sidebar:
    n_new = unread_count(role, school_id) if role != "Teacher" else 0
    if role != "Teacher" and st.button(f"✉️ Messages  ({n_new} new)" if n_new else "✉️ Messages", use_container_width=True,
                 type="primary" if st.session_state.get("view") == "messages" else "secondary", key="open_msgs"):
        st.session_state.view = "messages"
        st.rerun()

if st.session_state.get("view") == "messages" and role != "Teacher":
    render_messages_page(role, school_id, user["username"])
    st.stop()

topbar(f"Welcome back, {user['username']}")

# ====================== SUPER ADMIN ======================
if role == "SuperAdmin":
    st.session_state["school_level"] = None
    st.header("Owner Control Panel")
    st.caption("Full oversight of every school on the platform.")
    t1, t2, t3, t4, t5, t6 = st.tabs(["Schools", "Admins", "Requests", "Message Schools", "Conversations",
                                      "🏆 School Ranking"])
    with t6:
        render_school_ranking(kp="sr_owner")

    with t1:
        schools = sb.table("schools").select("*").execute().data or []
        st.dataframe(pd.DataFrame(schools), use_container_width=True, hide_index=True)
        with st.form("new_school"):
            name = st.text_input("School Name")
            level = st.selectbox("Level", ["Primary", "JSS", "Senior"])
            code = st.text_input("Code")
            if st.form_submit_button("Register") and name:
                sb.table("schools").insert({
                    "id": "sch" + str(uuid.uuid4())[:6],
                    "name": name, "level": level, "code": code, "active": True
                }).execute()
                st.success("School created.")
                st.rerun()

        if schools:
            st.markdown("#### Registered email for usernames")
            st.caption("When a school asks for its usernames, they are emailed only to this address.")
            sn = {s["id"]: s["name"] for s in schools}
            cur_mail = {s["id"]: s.get("contact_email") or "" for s in schools}
            pick_e = st.selectbox("School", list(sn), format_func=lambda i: sn[i], key="reg_pick")
            with st.form(f"reg_email_{pick_e}"):
                new_mail = st.text_input("Registered email", value=cur_mail[pick_e])
                if st.form_submit_button("Save email"):
                    if safe(lambda: sb.table("schools").update({"contact_email": new_mail.strip()})
                            .eq("id", pick_e).execute(), "Could not save the email") is not None:
                        st.session_state["owner_msg"] = f"Saved the registered email for {sn[pick_e]}."
                        st.rerun()
            if st.session_state.get("owner_msg", "").startswith("Saved the registered"):
                st.success(st.session_state.pop("owner_msg"))

        if schools:
            st.markdown("#### Remove a school")
            sname = {s["id"]: s["name"] for s in schools}
            doomed = st.selectbox("School", list(sname), format_func=lambda i: sname[i], key="owner_del_school")
            st.error(f"This permanently deletes **{sname[doomed]}** and its admins, students, teachers, "
                     "marks, classes and records. This cannot be undone.")
            if st.checkbox("I understand and want to delete this school", key="owner_del_ok"):
                if st.button("🗑️ Delete school permanently", type="primary", key="owner_del_btn"):
                    ok = safe(lambda: sb.table("users").delete().eq("school_id", doomed).execute(),
                              "Could not remove the school's admins")
                    if ok is not None:
                        ok = safe(lambda: sb.table("schools").delete().eq("id", doomed).execute(),
                                  "Could not delete the school")
                    if ok is not None:
                        refresh()
                        st.session_state["owner_msg"] = f"Deleted {sname[doomed]}."
                        st.rerun()
            if st.session_state.pop("owner_msg", None):
                st.success("School deleted.")

    with t2:
        with st.form("new_admin"):
            uname = st.text_input("Username")
            pwd = st.text_input("Password", type="password")
            schools = sb.table("schools").select("id,name").execute().data
            sid = st.selectbox("School", [s["id"] for s in schools], format_func=lambda i: next(s["name"] for s in schools if s["id"]==i))
            if st.form_submit_button("Create Admin"):
                uname = uname.strip()
                if not uname or len(pwd) < 8:
                    st.error("Username required and password must be at least 8 characters.")
                elif safe(lambda: sb.table("users").select("username").eq("username", uname).execute().data,
                          "Could not check username"):
                    st.error("That username already exists.")
                elif safe(lambda: sb.table("users").insert({
                        "username": uname, "password_hash": hash_password(pwd),
                        "role": "SchoolAdmin", "school_id": sid}).execute(), "Could not create admin") is not None:
                    st.success("Admin created.")
                    st.rerun()
        render_user_editor()

    with t3:
        reqs = sb.table("registration_requests").select("*").order("date", desc=True).execute().data
        if not reqs:
            st.info("No requests.")
        else:
            for r in reqs:
                if r["status"] == "Pending":
                    with st.expander(f"{r['school_name']} — {r['contact_name']}"):
                        st.write(f"{r['contact_email']} | {r['phone']}")
                        if st.button("Approve", key=f"a{r['id']}"):
                            sb.table("schools").insert({
                                "id": "sch" + str(uuid.uuid4())[:6],
                                "name": r["school_name"], "level": r["level"],
                                "code": r["school_name"][:3].upper(), "active": True,
                                "contact_email": r.get("contact_email") or ""
                            }).execute()
                            sb.table("registration_requests").update({"status": "Approved"}).eq("id", r["id"]).execute()
                            st.rerun()
                        if st.button("Reject", key=f"r{r['id']}"):
                            sb.table("registration_requests").update({"status": "Rejected"}).eq("id", r["id"]).execute()
                            st.rerun()
            st.dataframe(pd.DataFrame(reqs)[["school_name", "level", "status", "date"]], use_container_width=True, hide_index=True)

    with t4:
        st.subheader("Message schools")
        st.caption("Send an SMS to parents, learners and teachers across any school on the platform.")
        all_schools = sb.table("schools").select("id,name").execute().data or []
        if not all_schools:
            st.info("No schools registered yet.")
        else:
            sname = {s["id"]: s["name"] for s in all_schools}
            target = st.multiselect("Send to schools", list(sname), default=list(sname),
                                    format_func=lambda i: sname[i], key="owner_sms_schools")
            message = st.text_area("Message", key="owner_sms_msg", max_chars=480)
            phones = []
            if target:
                studs = sb.table("students").select("phone").in_("school_id", target).execute().data or []
                teaches = sb.table("teachers").select("phone").in_("school_id", target).execute().data or []
                phones = [p["phone"] for p in studs + teaches if p.get("phone")]
            unique = sorted(set(phones))
            st.caption(f"{len(unique)} unique number(s) across {len(target)} school(s).")
            manual = st.text_input("Add extra numbers (comma-separated)", key="owner_sms_extra")
            recipients = list(unique)
            if manual:
                recipients += [normalize_phone(x) for x in manual.split(",") if x.strip()]
            recipients = sorted(set(r for r in recipients if r))
            ca, cb = st.columns(2)
            if ca.button(f"💬 Post to {len(target)} school inbox(es)", disabled=not (message.strip() and target),
                         key="owner_post"):
                if post_to_schools(target, message):
                    st.success("Posted to the school inboxes.")
            if cb.button(f"📱 Send SMS to {len(recipients)} recipient(s)", type="primary",
                         disabled=not (message.strip() and recipients), key="owner_sms_send"):
                result = send_bulk_sms(recipients, message)
                if result["success"]:
                    st.success(f"SMS sent to {len(recipients)} recipient(s).")
                else:
                    st.error(result["error"])

    with t5:
        render_owner_conversations()

# ====================== TEACHER ======================
elif role == "Teacher":
    render_teacher_portal(user)

# ====================== SCHOOL ADMIN ======================
else:
    if not school_id:
        st.error("No school assigned.")
        st.stop()

    school = safe(lambda: sb.table("schools").select("*").eq("id", school_id).execute().data, "Could not load school")
    if not school:
        st.error("School not found.")
        st.stop()
    st.session_state["school_level"] = school[0].get("level")
    st.markdown(f'<span class="badge">🏫 {html.escape(school[0]["name"])} · {html.escape(school[0]["level"])}</span>', unsafe_allow_html=True)

    panel = st.session_state.get("panel")
    if panel in ("grading", "knec", "online"):
        render_panel(panel, school_id, school[0], user)
    else:
        render_home_panels(school_id, school[0])
        tabs = st.tabs(["🏠 Dashboard", "🎓 Students", "👩‍🏫 Teachers", "🗓️ Attendance",
                        "📈 Analysis", "🖨️ Report Forms", "💬 Messages", "🏆 School Rank"])

        with tabs[7]:
            render_school_ranking(school_id, school[0]["level"], kp="sr_admin")

        with tabs[0]:
            render_dashboard(school_id)

        with tabs[1]:
            render_students(school_id)

        with tabs[2]:
            render_teachers_admin(school_id, school[0])

        with tabs[3]:
            students = safe(lambda: sb.table("students").select("id,name").eq("school_id", school_id).execute().data,
                            "Could not load students") or []
            if students:
                adate = st.date_input("Date", date.today(), key="att_date")
                existing = safe(lambda: sb.table("attendance").select("student_id").eq("school_id", school_id)
                                .eq("date", str(adate)).execute().data, "Could not load attendance") or []
                done = {r["student_id"] for r in existing}
                reg = pd.DataFrame([{"id": x["id"], "Student": x["name"], "Status": "Present"}
                                    for x in sorted(students, key=lambda x: x["name"]) if x["id"] not in done])
                if done:
                    st.caption(f"{len(done)} already recorded for {adate}.")
                if reg.empty:
                    st.success("Everyone is recorded for this date.")
                else:
                    edited = st.data_editor(
                        reg, hide_index=True, key=f"reg_{adate}", disabled=["id", "Student"],
                        column_config={"id": None, "Status": st.column_config.SelectboxColumn(
                            options=["Present", "Absent", "Late"], required=True)})
                    if st.button("Save register", type="primary", key="att_save"):
                        rows = [{"id": str(uuid.uuid4())[:8], "school_id": school_id, "student_id": r["id"],
                                 "date": str(adate), "status": r["Status"]} for _, r in edited.iterrows()]
                        if safe(lambda: sb.table("attendance").insert(rows).execute(), "Could not save register") is not None:
                            st.success(f"Saved {len(rows)} records.")
                            st.rerun()
            att = safe(lambda: sb.table("attendance").select("*").eq("school_id", school_id)
                       .order("date", desc=True).limit(500).execute().data, "Could not load attendance")
            if att:
                st.dataframe(pd.DataFrame(att), use_container_width=True, hide_index=True)

        with tabs[4]:
            render_analysis(school_id, school[0]["level"], rules=None, all_view=True, kp="ad")

        with tabs[5]:
            render_report_forms(school_id, school[0], rules=None, kp="ar")

        with tabs[6]:
            render_school_messages(school_id, user["username"])
            st.divider()
            st.subheader("Bulk SMS")
            message = st.text_area("Message")
            studs = sb.table("students").select("phone").eq("school_id", school_id).execute().data
            teaches = sb.table("teachers").select("phone").eq("school_id", school_id).execute().data
            phones = [p["phone"] for p in studs + teaches if p.get("phone")]
            selected = st.multiselect("Recipients", list(set(phones)))
            manual = st.text_input("Or comma-separated numbers")
            recipients = selected[:]
            if manual:
                recipients += [normalize_phone(x) for x in manual.split(",") if x.strip()]
            recipients = sorted(set(r for r in recipients if r))
            st.caption(f"{len(recipients)} recipient(s).")
            if st.button("Send SMS", type="primary", disabled=not (message.strip() and recipients), key="admin_sms_send"):
                result = send_bulk_sms(recipients, message, school_id)
                if result["success"]:
                    st.success(f"SMS sent to {len(recipients)} recipient(s).")
                else:
                    st.error(result["error"])
