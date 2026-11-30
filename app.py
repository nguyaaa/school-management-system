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

st.set_page_config(page_title="School Management System", layout="wide", page_icon="🏫")

# ---------------------------------------------------------------------------
# Supabase
# ---------------------------------------------------------------------------
SUPABASE_URL = os.getenv("SUPABASE_URL", "")
SUPABASE_KEY = os.getenv("SUPABASE_KEY", "")

def get_supabase() -> Client:
    if not SUPABASE_URL or not SUPABASE_KEY:
        st.error("Supabase not configured. Set SUPABASE_URL and SUPABASE_KEY in secrets.")
        st.stop()
    return create_client(SUPABASE_URL, SUPABASE_KEY)

sb = get_supabase()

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

    def hp(p):
        return hash_password(p)

    users = [
        {"username": "superadmin", "password_hash": hp("super123"), "role": "SuperAdmin", "school_id": None},
        {"username": "admin_primary", "password_hash": hp("admin123"), "role": "SchoolAdmin", "school_id": "sch001"},
        {"username": "admin_jss", "password_hash": hp("admin123"), "role": "SchoolAdmin", "school_id": "sch002"},
        {"username": "admin_senior", "password_hash": hp("admin123"), "role": "SchoolAdmin", "school_id": "sch003"},
    ]
    sb.table("users").insert(users).execute()

seed_if_empty()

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
    return str(grade or "").startswith("Grade") and grade_number(grade) >= 7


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


@st.cache_data(ttl=30, show_spinner=False)
def load(table: str, sid: str) -> list:
    """Cached read of a whole table for one school (cuts repeated DB calls)."""
    return sb.table(table).select("*").eq("school_id", sid).execute().data or []


def refresh():
    load.clear()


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


def render_grades(school_id: str, level: str = ""):
    """Grading module: continuous assessment, tests and exams. KNEC projects are separate."""
    students = load("students", school_id)
    subjects = load("subjects", school_id)
    tasks = [t for t in load("assessment_tasks", school_id) if t["task_type"] != "KNEC Project"]

    hero("📝 Grading Hub", "Subjects, class tasks, tests and exams · marks, reports and rankings", "grading")
    tabs = st.tabs(["📚 Subjects & Tasks", "✏️ Enter Marks", "🧾 Results", "📊 Reports", "🏆 Rankings"])
    with tabs[0]:
        _tab_subjects_tasks(school_id, subjects, tasks, level)
    with tabs[1]:
        _tab_marks(school_id, students, subjects, tasks)
    with tabs[2]:
        _tab_results(school_id, students, subjects, tasks)
    with tabs[3]:
        _tab_reports(school_id, students, subjects, tasks, kp="rp")
    with tabs[4]:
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
def _tab_portfolios(school_id, tasks, subjects):
    proj = [t for t in tasks if t["task_type"] == "KNEC Project"]
    if not proj:
        st.info("Design your project tasks first (**KNEC Project → Design tasks**).")
        return
    sub_name = {s["id"]: s["name"] for s in subjects}
    tid = pick_project(tasks, subjects, "pf")["id"]
    groups = safe(lambda: sb.table("project_groups").select("id,name").eq("task_id", tid)
                  .order("created_at").execute().data, "Could not load groups") or []
    if not groups:
        st.info("Create groups for this project first (KNEC Groups tab).")
        return
    gname = {g["id"]: g["name"] for g in groups}

    with st.form("upload_portfolio", clear_on_submit=True):
        gid = st.selectbox("Group", list(gname), format_func=lambda i: gname[i])
        title = st.text_input("Portfolio item title (e.g. Design sketch, Final product video)")
        desc = st.text_area("Description / notes")
        files = st.file_uploader(
            f"Photos, videos or documents (max {MAX_UPLOAD_MB} MB each)", accept_multiple_files=True,
            type=["jpg", "jpeg", "png", "webp", "mp4", "mov", "webm", "pdf", "doc", "docx"])
        if st.form_submit_button("Upload to portfolio"):
            if not files:
                st.error("Choose at least one file.")
            else:
                ok = 0
                for f in files:
                    data = f.getvalue()
                    if len(data) > MAX_UPLOAD_MB * 1024 * 1024:
                        st.error(f"{f.name} is larger than {MAX_UPLOAD_MB} MB - skipped.")
                        continue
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
                    st.success(f"Uploaded {ok} file(s).")
                    st.rerun()

    items = safe(lambda: sb.table("project_portfolios").select("*").eq("task_id", tid)
                 .order("uploaded_at", desc=True).execute().data, "Could not load portfolio") or []
    st.subheader("Portfolio by group")
    for gid, name in gname.items():
        mine = [i for i in items if i["group_id"] == gid]
        with st.expander(f"📁 {name} - {len(mine)} item(s)"):
            if not mine:
                st.caption("Nothing uploaded yet.")
            for it in mine:
                st.markdown(f"**{it['title']}**  ·  {it['file_name']}  ·  {it['uploaded_at'][:10]}")
                if it.get("description"):
                    st.caption(it["description"])
                url = signed_url(it["file_path"])
                ftype = it.get("file_type") or ""
                if not url:
                    st.warning("Could not create a view link for this file.")
                elif ftype.startswith("image"):
                    st.image(url, width=420)
                elif ftype.startswith("video"):
                    st.video(url)
                else:
                    st.markdown(f"[Open document]({url})")
                if st.button("Delete item", key=f"di_{it['id']}"):
                    safe(lambda: sb.storage.from_(BUCKET).remove([it["file_path"]]),
                         "Could not delete file")
                    safe(lambda: sb.table("project_portfolios").delete().eq("id", it["id"]).execute(),
                         "Could not delete record")
                    st.rerun()
                st.divider()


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
    lv = st.radio("Level", ["Primary", "JSS"], index=default, horizontal=True, key="knec_level",
                  format_func=lambda x: f"{x} ({len(KNEC_SUBJECTS[x])} subjects)")
    knec = [t for t in tasks if t["task_type"] == "KNEC Project"]
    t1, t2, t3, t4, t5, t6 = st.tabs(["🧩 Design tasks", "✏️ Enter marks", "👥 Groups", "📁 Portfolios",
                                      "📋 Class summary", "🏆 Rankings"])
    with t1:
        _knec_design(school_id, lv, subjects, knec)
    with t2:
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
        grade = st.selectbox("Class grade (leave blank for the whole school)", [""] + STANDARD_GRADES, key="oc_grade")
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
        grade = st.selectbox("Grade (leave blank for all)", [""] + STANDARD_GRADES, key="mt_grade")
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
            files = st.file_uploader(
                f"Files (max {MAX_UPLOAD_MB} MB each)", accept_multiple_files=True,
                type=["pdf", "doc", "docx", "ppt", "pptx", "xls", "xlsx", "jpg", "jpeg", "png", "mp4", "mp3", "txt", "zip"])
            link = st.text_input("...or paste a link (YouTube, Google Drive, website)")
            if st.form_submit_button("Add to library"):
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
                    for f in files or []:
                        data = f.getvalue()
                        if len(data) > MAX_UPLOAD_MB * 1024 * 1024:
                            st.error(f"{f.name} is larger than {MAX_UPLOAD_MB} MB - skipped.")
                            continue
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
    f1, f2, f3, f4 = st.columns(4)
    fs = f1.selectbox("Subject", ["All"] + list(sub_name), format_func=lambda i: sub_name.get(i, "All subjects"), key="ml_sub")
    fg = f2.selectbox("Grade", ["All"] + sorted({m["grade"] for m in mats if m.get("grade")}, key=grade_sort_key), key="ml_grade")
    ft = f3.selectbox("Type", ["All"] + MATERIAL_TYPES, key="ml_type")
    q = f4.text_input("Search title", key="ml_q").strip().lower()
    view = [m for m in mats
            if (fs == "All" or m.get("subject_id") == fs) and (fg == "All" or m.get("grade") == fg)
            and (ft == "All" or m.get("category") == ft) and (not q or q in m["title"].lower())]
    st.caption(f"{len(view)} of {len(mats)} item(s)")
    for m in view:
        with st.container(border=True):
            _material_line(m)
            meta = " · ".join(x for x in [
                m.get("category"), sub_name.get(m.get("subject_id")),
                class_label(m.get("grade"), m.get("stream")) if m.get("grade") else "All classes",
                f"by {m['uploaded_by']}" if m.get("uploaded_by") else "", str(m.get("uploaded_at", ""))[:10]] if x)
            st.caption(meta)
            if m.get("description"):
                st.write(m["description"])
            a, b = st.columns(2)
            if m.get("file_path") and a.button("🔗 Create 7-day share link", key=f"shr_{m['id']}"):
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


def _bubbles(msgs: list):
    for m in msgs:
        who = "assistant" if m["sender_role"] == "owner" else "user"
        with st.chat_message(who):
            st.markdown(f"**{html.escape(m['sender'])}** · {str(m['created_at'])[:16].replace('T', ' ')}")
            if m.get("title"):
                st.markdown(f"##### 📌 {html.escape(m['title'])}")
            st.write(m["body"])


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
        _bubbles(msgs[-50:])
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
        _bubbles(msgs[-50:])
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
ALIASES = {
    "name": ["name", "student", "student name", "full name", "fullname", "pupil", "pupil name",
             "learner", "learner name"],
    "grade": ["grade", "class", "form", "level", "std", "standard", "year"],
    "stream": ["stream", "streams", "section", "class stream"],
    "email": ["email", "e-mail", "email address"],
    "phone": ["phone", "phone number", "mobile", "tel", "telephone", "contact",
              "parent phone", "guardian phone", "parent contact"],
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
        xl = pd.ExcelFile(io.BytesIO(data))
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
                             "Phone": ["0712345678", "0723456789", "0734567890"], "Email": ["", "", ""]})
    st.download_button("⬇️ Download template (CSV)", template.to_csv(index=False).encode(),
                       "students_template.csv", "text/csv")

    up_key = f"stu_upload_{st.session_state.get('upl_n', 0)}"
    f = st.file_uploader("Student list (CSV or Excel)", type=["csv", "xlsx"], key=up_key)
    if not f:
        st.caption("The first row must be the column headings, e.g. Name, Class, Stream, Phone, Email.")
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
    mc = st.columns(5)

    def pick(i, label, key):
        idx = cols.index(det[key]) + 1 if det.get(key) in cols else 0
        return mc[i].selectbox(label, [NO_COL] + cols, index=idx, key=f"map_{key}_{up_key}")

    name_col = pick(0, "Student name", "name")
    grade_col = pick(1, "Grade / Class", "grade")
    stream_col = pick(2, "Stream (optional)", "stream")
    phone_col = pick(3, "Phone", "phone")
    email_col = pick(4, "Email", "email")
    if name_col == NO_COL:
        st.error("Choose which column holds the student names.")
        return
    default_grade = st.selectbox(
        "Grade for rows that have no grade in the file", ["(leave blank)"] + STANDARD_GRADES,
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
        "Phone": col(phone_col).map(normalize_phone),
        "Email": col(email_col).astype(str).str.strip(),
    })

    st.markdown("##### 2 · Review and fix")
    extra = sorted({g for g in prev["Grade"] if g and g not in STANDARD_GRADES})
    opts = [""] + STANDARD_GRADES + extra
    sig = f"{f.name}_{f.size}_{name_col}_{grade_col}_{stream_col}_{phone_col}_{email_col}_{default_grade}"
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
    dup_file = chosen.duplicated("_key")
    in_system = chosen["_key"].isin(existing)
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
        records = [{"id": uuid.uuid4().hex[:10], "school_id": school_id, "name": r.Name,
                    "grade": r.Grade, "stream": r.Stream, "email": r.Email, "phone": r.Phone}
                   for r in ready.itertuples()]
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
        for c in ("grade", "stream", "phone", "email"):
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
        q = f3.text_input("Search by name or phone", key="stu_search")
        if pick_g != "All grades":
            df = df[df["grade"] == pick_g]
        if pick_s != "All streams":
            df = df[df["stream"] == pick_s]
        if q.strip():
            ql = q.strip().lower()
            df = df[df["name"].str.lower().str.contains(ql, na=False)
                    | df["phone"].str.contains(ql, na=False)]
        df = df.sort_values(["_o", "grade", "stream", "name"])
        st.caption(f"Showing {len(df)} of {len(students)} students")
        st.dataframe(df[["name", "grade", "stream", "phone", "email"]].rename(columns=str.title),
                     use_container_width=True, hide_index=True)

    with st.expander("➕ Add one student"):
        grade = st.selectbox("Grade", [""] + STANDARD_GRADES, key="add1_grade")
        with st.form("add_student", clear_on_submit=True):
            c1, c2 = st.columns(2)
            name = c1.text_input("Name")
            stream = c2.selectbox("Stream", [""] + streams_for(grade, class_streams, students))
            phone = c1.text_input("Phone")
            email = c2.text_input("Email")
            if st.form_submit_button("Add student") and name.strip():
                res = safe(lambda: sb.table("students").insert({
                    "id": uuid.uuid4().hex[:10], "school_id": school_id, "name": tidy_name(name),
                    "grade": grade, "stream": stream, "email": email.strip(),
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
        g = c1.selectbox("Grade", STANDARD_GRADES, index=STANDARD_GRADES.index("Grade 7"))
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
    tg = t1.selectbox("Move to grade", STANDARD_GRADES, key="mv_g")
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
</style>
""", unsafe_allow_html=True)

# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------
if "logged_in" not in st.session_state:
    st.session_state.logged_in = False
    st.session_state.user = None

if not st.session_state.logged_in:
    hero("🏫 Multi-School Management System", "Students, grades, KNEC projects and SMS - all in one place.")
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
        with st.expander("Demo accounts"):
            st.markdown("""
            Super Admin: `superadmin` / `super123`  
            Primary: `admin_primary` / `admin123`  
            JSS: `admin_jss` / `admin123`  
            Senior: `admin_senior` / `admin123`
            """)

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
    n_new = unread_count(role, school_id)
    if st.button(f"✉️ Messages  ({n_new} new)" if n_new else "✉️ Messages", use_container_width=True,
                 type="primary" if st.session_state.get("view") == "messages" else "secondary", key="open_msgs"):
        st.session_state.view = "messages"
        st.rerun()

if st.session_state.get("view") == "messages":
    render_messages_page(role, school_id, user["username"])
    st.stop()

hero("🏫 School Management System", f"Welcome back, {user['username']} · your data is stored securely in the cloud")

# ====================== SUPER ADMIN ======================
if role == "SuperAdmin":
    st.header("Owner Control Panel")
    st.caption("Full oversight of every school on the platform.")
    t1, t2, t3, t4, t5 = st.tabs(["Schools", "Admins", "Requests", "Message Schools", "Conversations"])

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
            if st.form_submit_button("Create Admin") and uname:
                sb.table("users").insert({
                    "username": uname,
                    "password_hash": hash_password(pwd),
                    "role": "SchoolAdmin",
                    "school_id": sid
                }).execute()
                st.success("Admin created.")
                st.rerun()
        users = sb.table("users").select("username,role,school_id").execute().data
        st.dataframe(pd.DataFrame(users), use_container_width=True, hide_index=True)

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
                                "code": r["school_name"][:3].upper(), "active": True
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

# ====================== SCHOOL ADMIN ======================
else:
    if not school_id:
        st.error("No school assigned.")
        st.stop()

    school = sb.table("schools").select("*").eq("id", school_id).execute().data
    if not school:
        st.error("School not found.")
        st.stop()
    st.markdown(f'<span class="badge">🏫 {html.escape(school[0]["name"])} · {html.escape(school[0]["level"])}</span>', unsafe_allow_html=True)

    tabs = st.tabs(["🏠 Dashboard", "🎓 Students", "👩‍🏫 Teachers", "🗓️ Attendance", "📝 Grading",
                    "🎯 KNEC Projects", "💻 Online Classes", "💬 Messages"])

    with tabs[0]:
        render_dashboard(school_id)

    with tabs[1]:
        render_students(school_id)

    with tabs[2]:
        with st.form("add_teacher"):
            name = st.text_input("Name")
            subject = st.text_input("Subject")
            email = st.text_input("Email")
            phone = st.text_input("Phone")
            if st.form_submit_button("Add") and name:
                sb.table("teachers").insert({
                    "id": str(uuid.uuid4())[:8],
                    "school_id": school_id,
                    "name": name, "subject": subject, "email": email, "phone": phone
                }).execute()
                refresh()
                st.success("Added")
                st.rerun()
        teachers = sb.table("teachers").select("*").eq("school_id", school_id).execute().data
        if teachers:
            st.dataframe(pd.DataFrame(teachers), use_container_width=True, hide_index=True)

    with tabs[3]:
        students = sb.table("students").select("id,name").eq("school_id", school_id).execute().data
        if students:
            with st.form("att"):
                sid = st.selectbox("Student", [s["id"] for s in students], format_func=lambda i: next(s["name"] for s in students if s["id"]==i))
                status = st.selectbox("Status", ["Present", "Absent", "Late"])
                adate = st.date_input("Date", date.today())
                if st.form_submit_button("Record"):
                    sb.table("attendance").insert({
                        "id": str(uuid.uuid4())[:8],
                        "school_id": school_id,
                        "student_id": sid,
                        "date": str(adate),
                        "status": status
                    }).execute()
                    st.success("Recorded")
                    st.rerun()
        att = sb.table("attendance").select("*").eq("school_id", school_id).execute().data
        if att:
            st.dataframe(pd.DataFrame(att), use_container_width=True, hide_index=True)

    with tabs[4]:
        render_grades(school_id, school[0]["level"])

    with tabs[5]:
        render_knec(school_id, school[0]["level"])

    with tabs[6]:
        render_online(school_id, school[0]["name"], user["username"])

    with tabs[7]:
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
            recipients += [x.strip() for x in manual.split(",") if x.strip()]
        if st.button("Send SMS") and message and recipients:
            result = send_bulk_sms(recipients, message, school_id)
            st.success("Sent!") if result["success"] else st.error(result["error"])
