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
import os
import uuid
from datetime import date

import pandas as pd
import streamlit as st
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
TASK_TYPES = ["Class Task", "Test", "Exam", "KNEC Project"]
TERMS = ["Term 1", "Term 2", "Term 3"]
# CBC performance levels: (minimum %, code, meaning). Edit to match your school policy.
LEVELS = [
    (75, "EE", "Exceeding Expectation"),
    (50, "ME", "Meeting Expectation"),
    (25, "AE", "Approaching Expectation"),
    (0, "BE", "Below Expectation"),
]


def level_for(pct) -> str:
    if pct is None or pd.isna(pct):
        return ""
    for floor, code, _ in LEVELS:
        if pct >= floor:
            return code
    return "BE"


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


def render_grades(school_id: str):
    students = load("students", school_id)
    subjects = load("subjects", school_id)
    tasks = load("assessment_tasks", school_id)

    tabs = st.tabs(["📚 Subjects & Tasks", "✏️ Enter Marks", "👥 KNEC Groups",
                    "📁 Portfolios", "📊 Reports"])
    with tabs[0]:
        _tab_subjects_tasks(school_id, subjects, tasks)
    with tabs[1]:
        _tab_marks(school_id, students, subjects, tasks)
    with tabs[2]:
        _tab_groups(school_id, students, tasks, subjects)
    with tabs[3]:
        _tab_portfolios(school_id, tasks, subjects)
    with tabs[4]:
        _tab_reports(school_id, students, subjects, tasks)

    legacy = load("grades", school_id)
    if legacy:
        with st.expander("Older single-score grades (kept for reference)"):
            st.dataframe(pd.DataFrame(legacy), use_container_width=True, hide_index=True)


# ----------------------------- Subjects & tasks -----------------------------
def _tab_subjects_tasks(school_id, subjects, tasks):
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
        st.info("Add a task of type **KNEC Project** (Subjects & Tasks tab) to start forming groups.")
        return
    sub_name = {s["id"]: s["name"] for s in subjects}
    pmap = {t["id"]: t for t in proj}
    tid = st.selectbox(
        "KNEC project", list(pmap), key="gr_task",
        format_func=lambda i: f"{sub_name.get(pmap[i]['subject_id'], '?')} - {pmap[i]['title']} "
                              f"({pmap[i]['term']} {pmap[i]['year']})")
    task = pmap[tid]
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
        st.info("Add a **KNEC Project** task first.")
        return
    sub_name = {s["id"]: s["name"] for s in subjects}
    pmap = {t["id"]: t for t in proj}
    tid = st.selectbox(
        "KNEC project", list(pmap), key="pf_task",
        format_func=lambda i: f"{sub_name.get(pmap[i]['subject_id'], '?')} - {pmap[i]['title']} "
                              f"({pmap[i]['term']} {pmap[i]['year']})")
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


# ---------------------------------- Reports ---------------------------------
def _tab_reports(school_id, students, subjects, tasks):
    scores = load("task_scores", school_id)
    if not scores or not tasks:
        st.info("Marks will appear here once you save some.")
        return
    s_name = {s["id"]: s["name"] for s in students}
    sub_name = {s["id"]: s["name"] for s in subjects}

    sc = pd.DataFrame(scores)[["task_id", "student_id", "marks", "remarks"]]
    tk = (pd.DataFrame(tasks)[["id", "subject_id", "title", "task_type", "term", "year",
                               "max_marks", "weight"]].rename(columns={"id": "task_id"}))
    m = sc.merge(tk, on="task_id")
    for col in ("marks", "max_marks", "weight"):
        m[col] = m[col].astype(float)

    f1, f2, f3 = st.columns(3)
    term = f1.selectbox("Term", ["All"] + TERMS, key="rp_term")
    year = f2.selectbox("Year", ["All"] + sorted(m["year"].unique().tolist(), reverse=True), key="rp_year")
    grades = sorted({(s.get("grade") or "").strip() for s in students if (s.get("grade") or "").strip()})
    grade = f3.selectbox("Class", ["All"] + grades, key="rp_grade")
    if term != "All":
        m = m[m["term"] == term]
    if year != "All":
        m = m[m["year"] == year]
    if grade != "All":
        ids = {s["id"] for s in students if (s.get("grade") or "").strip() == grade}
        m = m[m["student_id"].isin(ids)]
    if m.empty:
        st.info("No marks match these filters.")
        return

    m["pct"] = m["marks"] / m["max_marks"] * 100
    m["pw"] = m["pct"] * m["weight"]
    g = m.groupby(["student_id", "subject_id"]).agg(pw=("pw", "sum"), w=("weight", "sum")).reset_index()
    g["pct"] = (g["pw"] / g["w"]).round(1)
    piv = g.pivot(index="student_id", columns="subject_id", values="pct")
    piv.columns = [sub_name.get(c, c) for c in piv.columns]
    piv["Average %"] = piv.mean(axis=1).round(1)
    piv["Level"] = piv["Average %"].map(level_for)
    piv["Rank"] = piv["Average %"].rank(ascending=False, method="min").astype(int)
    piv.insert(0, "Student", piv.index.map(lambda i: s_name.get(i, i)))
    piv = piv.sort_values("Rank")

    st.subheader("Class summary (subject scores in %)")
    st.dataframe(piv, use_container_width=True, hide_index=True)
    st.caption("Levels: " + " · ".join(f"{c} = {n} (≥{f}%)" for f, c, n in LEVELS))
    st.download_button("⬇️ Download CSV", piv.to_csv(index=False).encode(),
                       "class_summary.csv", "text/csv")

    st.subheader("Student breakdown")
    sid = st.selectbox("Student", piv.index.tolist(), format_func=lambda i: s_name.get(i, i), key="rp_stu")
    d = m[m["student_id"] == sid].copy()
    d["Subject"] = d["subject_id"].map(sub_name)
    d["Level"] = d["pct"].map(level_for)
    d["pct"] = d["pct"].round(1)
    st.dataframe(
        d[["Subject", "title", "task_type", "term", "year", "marks", "max_marks", "pct", "Level", "remarks"]]
        .rename(columns={"title": "Task", "task_type": "Type", "term": "Term", "year": "Year",
                         "marks": "Marks", "max_marks": "Out of", "pct": "%", "remarks": "Remarks"})
        .sort_values(["Subject", "Year", "Term"]),
        use_container_width=True, hide_index=True)


# ---------------------------------------------------------------------------
# Theme
# ---------------------------------------------------------------------------
st.markdown("""
<style>
    .main { background-color: #f8fafc; }
    h1, h2, h3 { color: #1e3a5f; }
    .stButton>button { background-color: #2563eb; color: white; border-radius: 8px; }
</style>
""", unsafe_allow_html=True)

# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------
if "logged_in" not in st.session_state:
    st.session_state.logged_in = False
    st.session_state.user = None

if not st.session_state.logged_in:
    st.title("🏫 Multi-School Management System")
    st.markdown("### Login (Supabase)")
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

st.title("🏫 School Management System")
st.caption("Powered by Supabase — data is permanently stored in the cloud.")

# ====================== SUPER ADMIN ======================
if role == "SuperAdmin":
    st.header("Host Control Panel")
    t1, t2, t3, t4 = st.tabs(["Schools", "Admins", "Requests", "Bulk SMS"])

    with t1:
        schools = sb.table("schools").select("*").execute().data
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
        st.subheader("Bulk SMS")
        message = st.text_area("Message")
        # Collect phones
        studs = sb.table("students").select("phone").execute().data
        teaches = sb.table("teachers").select("phone").execute().data
        phones = [p["phone"] for p in studs + teaches if p.get("phone")]
        selected = st.multiselect("Recipients", list(set(phones)))
        manual = st.text_input("Or comma-separated numbers")
        recipients = selected[:]
        if manual:
            recipients += [x.strip() for x in manual.split(",") if x.strip()]
        if st.button("Send") and message and recipients:
            result = send_bulk_sms(recipients, message)
            st.success("Sent!") if result["success"] else st.error(result["error"])

# ====================== SCHOOL ADMIN ======================
else:
    if not school_id:
        st.error("No school assigned.")
        st.stop()

    school = sb.table("schools").select("*").eq("id", school_id).execute().data
    if not school:
        st.error("School not found.")
        st.stop()
    st.caption(f"**{school[0]['name']}** · {school[0]['level']}")

    tabs = st.tabs(["Dashboard", "Students", "Teachers", "Attendance", "Grades", "SMS"])

    with tabs[0]:
        students = sb.table("students").select("*").eq("school_id", school_id).execute().data
        teachers = sb.table("teachers").select("*").eq("school_id", school_id).execute().data
        c1, c2 = st.columns(2)
        c1.metric("Students", len(students))
        c2.metric("Teachers", len(teachers))
        if students:
            st.dataframe(pd.DataFrame(students), use_container_width=True, hide_index=True)

    with tabs[1]:
        with st.form("add_student"):
            name = st.text_input("Name")
            grade = st.text_input("Grade")
            email = st.text_input("Email")
            phone = st.text_input("Phone")
            if st.form_submit_button("Add") and name:
                sb.table("students").insert({
                    "id": str(uuid.uuid4())[:8],
                    "school_id": school_id,
                    "name": name, "grade": grade, "email": email, "phone": phone
                }).execute()
                refresh()
                st.success("Added")
                st.rerun()
        students = sb.table("students").select("*").eq("school_id", school_id).execute().data
        if students:
            st.dataframe(pd.DataFrame(students), use_container_width=True, hide_index=True)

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
        render_grades(school_id)

    with tabs[5]:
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
