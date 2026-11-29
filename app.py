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
    """No automatic demo data. Schools and users are created by the host."""
    return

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
# UI helpers (hero banner, stat cards)
# ---------------------------------------------------------------------------
def hero(title: str, subtitle: str = ""):
    st.markdown(f'<div class="hero"><h1>{title}</h1><p>{subtitle}</p></div>', unsafe_allow_html=True)


def stat_card(label: str, value, icon: str, tone: str) -> str:
    return (f'<div class="stat-card {tone}"><div class="stat-icon">{icon}</div>'
            f'<div><div class="stat-value">{value}</div><div class="stat-label">{label}</div></div></div>')


def class_chips(counts: dict) -> str:
    chips = "".join(
        f'<span class="chip"><b>{html.escape(str(g))}</b><i>{n}</i></span>'
        for g, n in counts.items())
    return f'<div class="chip-row">{chips}</div>'


# ---------------------------------------------------------------------------
# Students: bulk upload, automatic grade classification, class management
# ---------------------------------------------------------------------------
STANDARD_GRADES = (["PP1", "PP2"] + [f"Grade {n}" for n in range(1, 13)]
                   + [f"Form {n}" for n in range(1, 5)])
NO_COL = "— none —"
ALIASES = {
    "name": ["name", "student", "student name", "full name", "fullname", "pupil", "pupil name",
             "learner", "learner name"],
    "grade": ["grade", "class", "form", "level", "std", "standard", "stream", "year"],
    "email": ["email", "e-mail", "email address"],
    "phone": ["phone", "phone number", "mobile", "tel", "telephone", "contact",
              "parent phone", "guardian phone", "parent contact"],
}


def normalize_grade(raw) -> str:
    """'grade7', 'G7', 'Class 7', 'STD 7', '7' -> 'Grade 7'; 'pp 1' -> 'PP1'; 'form 2' -> 'Form 2'."""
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


def grade_sort_key(g: str):
    return (STANDARD_GRADES.index(g) if g in STANDARD_GRADES else len(STANDARD_GRADES), g or "")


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


def render_student_import(school_id: str, students: list):
    msg = st.session_state.pop("import_msg", None)
    if msg:
        st.success(msg)

    st.markdown("Upload your class list. Every learner is sorted into their grade automatically "
                "(`grade7`, `G7`, `Class 7` and `7` all become **Grade 7**), phone numbers are "
                "converted to `+254…` format, and duplicates are caught before anything is saved.")
    template = pd.DataFrame({"Name": ["Jane Wanjiru", "John Otieno"], "Class": ["Grade 7", "Grade 8"],
                             "Phone": ["0712345678", "0723456789"], "Email": ["", ""]})
    st.download_button("⬇️ Download template (CSV)", template.to_csv(index=False).encode(),
                       "students_template.csv", "text/csv")

    up_key = f"stu_upload_{st.session_state.get('upl_n', 0)}"
    f = st.file_uploader("Student list (CSV or Excel)", type=["csv", "xlsx"], key=up_key)
    if not f:
        st.caption("The first row must be the column headings, e.g. Name, Class, Phone, Email.")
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
    mc = st.columns(4)

    def pick(i, label, key):
        idx = cols.index(det[key]) + 1 if det.get(key) in cols else 0
        return mc[i].selectbox(label, [NO_COL] + cols, index=idx, key=f"map_{key}_{up_key}")

    name_col = pick(0, "Student name", "name")
    grade_col = pick(1, "Grade / Class", "grade")
    phone_col = pick(2, "Phone", "phone")
    email_col = pick(3, "Email", "email")
    if name_col == NO_COL:
        st.error("Choose which column holds the student names.")
        return
    default_grade = st.selectbox(
        "Grade for rows that have no grade in the file", ["(leave blank)"] + STANDARD_GRADES,
        key=f"defg_{up_key}")

    def col(c):
        return raw[c] if c != NO_COL else pd.Series([""] * len(raw))

    grades = col(grade_col).map(normalize_grade)
    if default_grade != "(leave blank)":
        grades = grades.where(grades != "", default_grade)
    prev = pd.DataFrame({
        "Import": True,
        "Name": col(name_col).map(tidy_name),
        "Grade": grades,
        "Phone": col(phone_col).map(normalize_phone),
        "Email": col(email_col).astype(str).str.strip(),
    })

    st.markdown("##### 2 · Review and fix")
    extra = sorted({g for g in prev["Grade"] if g and g not in STANDARD_GRADES})
    opts = [""] + STANDARD_GRADES + extra
    sig = f"{f.name}_{f.size}_{name_col}_{grade_col}_{phone_col}_{email_col}_{default_grade}"
    edited = st.data_editor(
        prev, key=f"stu_prev_{sig}", hide_index=True, use_container_width=True,
        height=min(420, 38 * (len(prev) + 1) + 3),
        column_config={
            "Import": st.column_config.CheckboxColumn("Import", width="small"),
            "Name": st.column_config.TextColumn("Name"),
            "Grade": st.column_config.SelectboxColumn("Grade", options=opts),
        })

    chosen = edited[edited["Import"]].copy()
    chosen["Name"] = chosen["Name"].fillna("").astype(str).str.strip()
    no_name = int((chosen["Name"] == "").sum())
    chosen = chosen[chosen["Name"] != ""]
    chosen["Grade"] = chosen["Grade"].fillna("")
    chosen["_key"] = list(zip(chosen["Name"].str.lower(), chosen["Grade"]))
    existing = {(s["name"].strip().lower(), normalize_grade(s.get("grade")))
                for s in students if s.get("name")}
    dup_file = chosen.duplicated("_key")
    in_system = chosen["_key"].isin(existing)
    skip_existing = st.checkbox("Skip students already in the system (same name and grade)", True)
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
        counts = ready["Grade"].replace("", "Unassigned").value_counts()
        counts = {g: int(counts[g]) for g in sorted(counts.index, key=grade_sort_key)}
        st.markdown(class_chips(counts), unsafe_allow_html=True)

    if st.button(f"✅ Import {len(ready)} students", type="primary", disabled=len(ready) == 0):
        records = [{"id": uuid.uuid4().hex[:10], "school_id": school_id, "name": r.Name,
                    "grade": r.Grade, "email": r.Email, "phone": r.Phone}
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
            refresh()
        if done == len(records):
            st.session_state["import_msg"] = f"Imported {done} students into {ready['Grade'].replace('', 'Unassigned').nunique()} class(es)."
            st.session_state["upl_n"] = st.session_state.get("upl_n", 0) + 1
            st.rerun()
        elif done:
            st.warning(f"Imported {done} of {len(records)}. Upload the file again - students "
                       "already added will be skipped.")


def _students_list(school_id: str, students: list):
    if not students:
        st.info("No students yet. Use **Bulk upload** to add a whole class list, or add one below.")
    else:
        df = pd.DataFrame(students)
        for c in ("grade", "phone", "email"):
            if c not in df:
                df[c] = ""
        df["grade"] = df["grade"].fillna("")
        df["_o"] = df["grade"].map(lambda g: grade_sort_key(normalize_grade(g))[0])
        grades = sorted({g for g in df["grade"] if g}, key=lambda g: grade_sort_key(normalize_grade(g)))
        f1, f2 = st.columns([1, 2])
        pick_g = f1.selectbox("Class", ["All classes"] + grades, key="stu_filter")
        q = f2.text_input("Search by name or phone", key="stu_search")
        if pick_g != "All classes":
            df = df[df["grade"] == pick_g]
        if q.strip():
            ql = q.strip().lower()
            df = df[df["name"].str.lower().str.contains(ql, na=False)
                    | df["phone"].fillna("").str.contains(ql, na=False)]
        df = df.sort_values(["_o", "grade", "name"])
        st.caption(f"Showing {len(df)} of {len(students)} students")
        st.dataframe(df[["name", "grade", "phone", "email"]].rename(columns=str.title),
                     use_container_width=True, hide_index=True)

    with st.expander("➕ Add one student"):
        with st.form("add_student", clear_on_submit=True):
            c1, c2 = st.columns(2)
            name = c1.text_input("Name")
            grade = c2.selectbox("Grade", [""] + STANDARD_GRADES)
            phone = c1.text_input("Phone")
            email = c2.text_input("Email")
            st.markdown("**Student Login (optional)**")
            stu_username = st.text_input("Username for student")
            stu_password = st.text_input("Password", type="password")
            if st.form_submit_button("Add student") and name.strip():
                sid = uuid.uuid4().hex[:10]
                res = safe(lambda: sb.table("students").insert({
                    "id": sid, "school_id": school_id, "name": tidy_name(name),
                    "grade": grade, "email": email.strip(), "phone": normalize_phone(phone),
                }).execute(), "Could not add student")
                if res is not None and stu_username and stu_password:
                    exists = sb.table("users").select("username").eq("username", stu_username).execute()
                    if exists.data:
                        st.error("Username already taken.")
                    else:
                        sb.table("users").insert({
                            "username": stu_username,
                            "password_hash": hash_password(stu_password),
                            "role": "Student",
                            "school_id": school_id,
                            "student_id": sid
                        }).execute()
                        st.success(f"Student added with login: {stu_username}")
                elif res is not None:
                    st.success("Student added (no login).")
                if res is not None:
                    refresh()
                    st.rerun()

    if students:
        with st.expander("🗑️ Remove students"):
            label = {s["id"]: f"{s['name']} ({s.get('grade') or 'no grade'})" for s in students}
            gone = st.multiselect("Students to remove", list(label), format_func=lambda i: label[i])
            if gone and st.checkbox("Yes, remove them permanently", key="rm_ok") and st.button("Remove"):
                if safe(lambda: sb.table("students").delete().in_("id", gone).execute(),
                        "Could not remove students") is not None:
                    refresh()
                    st.rerun()


def _students_classes(school_id: str, students: list):
    if not students:
        st.info("Add or upload students first.")
        return
    counts: dict = {}
    for s in students:
        g = (s.get("grade") or "").strip() or "Unassigned"
        counts[g] = counts.get(g, 0) + 1
    counts = {g: counts[g] for g in sorted(counts, key=lambda g: grade_sort_key(normalize_grade(g)
                                                                                 if g != "Unassigned" else ""))}
    st.markdown("##### Class sizes")
    st.markdown(class_chips(counts), unsafe_allow_html=True)

    st.markdown("##### Move students to another class")
    with st.form("move_students"):
        label = {s["id"]: f"{s['name']} ({s.get('grade') or 'no grade'})" for s in students}
        ids = st.multiselect("Students", list(label), format_func=lambda i: label[i])
        target = st.selectbox("Move to", STANDARD_GRADES)
        if st.form_submit_button("Move") and ids:
            if safe(lambda: sb.table("students").update({"grade": target}).in_("id", ids).execute(),
                    "Could not move students") is not None:
                refresh()
                st.rerun()

    st.markdown("##### Tidy existing grade names")
    changes = [(s["id"], s["name"], s.get("grade") or "", normalize_grade(s.get("grade")))
               for s in students if normalize_grade(s.get("grade")) != (s.get("grade") or "")]
    if not changes:
        st.success("All grade names are already in the standard format.")
    else:
        st.dataframe(pd.DataFrame(changes, columns=["id", "Student", "Current", "Standard"])
                     .drop(columns="id"), use_container_width=True, hide_index=True)
        st.caption("Class streams such as '7A' or '7 East' are folded into the grade (Grade 7).")
        if st.button(f"Standardise {len(changes)} grade name(s)"):
            by_new: dict = {}
            for sid, _, _, new in changes:
                by_new.setdefault(new, []).append(sid)
            ok = True
            for new, ids in by_new.items():
                ok &= safe(lambda: sb.table("students").update({"grade": new}).in_("id", ids).execute(),
                           "Could not update grades") is not None
            refresh()
            if ok:
                st.rerun()

    with st.expander("⚠️ Remove a whole class (e.g. to undo a wrong import)"):
        g = st.selectbox("Class", list(counts), key="rm_class")
        n = counts[g]
        st.warning(f"This permanently deletes {n} student(s) in '{g}'.")
        if st.checkbox("I understand", key="rm_class_ok") and st.button(f"Delete {n} students"):
            q = sb.table("students").delete().eq("school_id", school_id)
            q = q.eq("grade", "") if g == "Unassigned" else q.eq("grade", g)
            if safe(lambda: q.execute(), "Could not delete class") is not None:
                refresh()
                st.rerun()


def render_students(school_id: str):
    students = load("students", school_id)
    tabs = st.tabs(["👩‍🎓 All students", "⬆️ Bulk upload", "🏷️ Classes"])
    with tabs[0]:
        _students_list(school_id, students)
    with tabs[1]:
        render_student_import(school_id, students)
    with tabs[2]:
        _students_classes(school_id, students)


# ---------------------------------- Dashboard --------------------------------
def render_dashboard(school_id: str):
    students = load("students", school_id)
    teachers = load("teachers", school_id)
    subjects = load("subjects", school_id)
    tasks = load("assessment_tasks", school_id)
    groups = load("project_groups", school_id)

    counts: dict = {}
    for s in students:
        g = normalize_grade(s.get("grade")) or "Unassigned"
        counts[g] = counts.get(g, 0) + 1
    counts = {g: counts[g] for g in sorted(counts, key=lambda g: grade_sort_key("" if g == "Unassigned" else g))}

    cards = [("Students", len(students), "🎓", "blue"), ("Teachers", len(teachers), "👩‍🏫", "green"),
             ("Classes", len([g for g in counts if g != "Unassigned"]), "🏷️", "amber"),
             ("Assessment tasks", len(tasks), "📝", "violet")]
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
                    account = res.data[0]
                    # Block login if school is inactive
                    if account.get("school_id"):
                        sch = sb.table("schools").select("active").eq("id", account["school_id"]).execute()
                        if sch.data and not sch.data[0].get("active", True):
                            st.error("This school's account is currently inactive. Contact the host.")
                            st.stop()
                    st.session_state.logged_in = True
                    st.session_state.user = account
                    st.rerun()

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

hero("🏫 School Management System", f"Welcome back, {user['username']} · your data is stored securely in the cloud")

# ====================== SUPER ADMIN ======================
if role == "SuperAdmin":
    st.header("Host Control Panel")
    t1, t2, t3, t4 = st.tabs(["Schools", "Admins", "Requests", "Bulk SMS"])

    with t1:
        schools = sb.table("schools").select("*").execute().data or []
        if schools:
            df = pd.DataFrame(schools)
            df["Status"] = df["active"].map({True: "Active", False: "Inactive"})
            st.dataframe(df[["name", "level", "code", "Status"]], use_container_width=True, hide_index=True)

            st.subheader("Manage School")
            school_map = {s["id"]: s["name"] for s in schools}
            sid = st.selectbox("Select school", list(school_map), format_func=lambda i: school_map[i])
            selected = next(s for s in schools if s["id"] == sid)
            is_active = selected.get("active", True)

            c1, c2 = st.columns(2)
            if c1.button("Deactivate" if is_active else "Activate"):
                sb.table("schools").update({"active": not is_active}).eq("id", sid).execute()
                st.success(f"School {'deactivated' if is_active else 'activated'}.")
                st.rerun()

            if c2.button("Delete School Permanently", type="primary"):
                st.session_state["confirm_delete"] = sid

            if st.session_state.get("confirm_delete") == sid:
                st.warning(f"This will permanently delete **{selected['name']}** and ALL its data (students, teachers, grades, attendance, etc.).")
                if st.checkbox("I understand this cannot be undone") and st.button("Yes, delete everything"):
                    # Delete related data first
                    for table in ["students", "teachers", "classes", "attendance", "grades",
                                  "subjects", "assessment_tasks", "task_scores", "project_groups",
                                  "group_members", "project_portfolios", "sms_log"]:
                        try:
                            sb.table(table).delete().eq("school_id", sid).execute()
                        except Exception:
                            pass
                    # Delete users linked to this school
                    sb.table("users").delete().eq("school_id", sid).execute()
                    # Finally delete the school
                    sb.table("schools").delete().eq("id", sid).execute()
                    st.session_state.pop("confirm_delete", None)
                    st.success("School and all its data deleted.")
                    st.rerun()
        else:
            st.info("No schools yet.")

        st.subheader("Register New School")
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

# ====================== SCHOOL ADMIN / TEACHER / STUDENT ======================
else:
    if not school_id:
        st.error("No school assigned to this account.")
        st.stop()

    school = sb.table("schools").select("*").eq("id", school_id).execute().data
    if not school:
        st.error("School not found.")
        st.stop()
    st.markdown(f'<span class="badge">🏫 {html.escape(school[0]["name"])} · {html.escape(school[0]["level"])}</span>', unsafe_allow_html=True)

    if role == "Teacher":
        st.info("Teacher view — limited access. Full teacher dashboard coming next.")
        tabs = st.tabs(["🏠 Dashboard", "📝 Grades", "📊 Analytics"])
        with tabs[0]:
            render_dashboard(school_id)
        with tabs[1]:
            render_grades(school_id)
        with tabs[2]:
            st.info("Analytics view for teachers.")
    elif role == "Student":
        st.info("Student portal — view your results and materials.")
        st.subheader("My Results")
        st.caption("Student-specific results view coming next.")
    else:
        # School Admin (full access)
        tabs = st.tabs(["🏠 Dashboard", "🎓 Students", "👩‍🏫 Teachers", "🗓️ Attendance", "📝 Grades", 
                        "📊 Analytics", "💻 Online Classes", "📅 Timetables", "💬 SMS"])

    with tabs[0]:
        render_dashboard(school_id)

    with tabs[1]:
        render_students(school_id)

    with tabs[2]:
        st.subheader("Teachers")
        with st.form("add_teacher"):
            c1, c2 = st.columns(2)
            name = c1.text_input("Full Name")
            subject = c2.text_input("Subject")
            email = c1.text_input("Email")
            phone = c2.text_input("Phone")
            st.markdown("**Login Account (optional)**")
            username = st.text_input("Username for teacher")
            password = st.text_input("Password", type="password")
            if st.form_submit_button("Add Teacher") and name:
                tid = str(uuid.uuid4())[:8]
                sb.table("teachers").insert({
                    "id": tid, "school_id": school_id,
                    "name": name, "subject": subject, "email": email, "phone": phone
                }).execute()
                if username and password:
                    # Check username not taken
                    exists = sb.table("users").select("username").eq("username", username).execute()
                    if exists.data:
                        st.error("Username already taken.")
                    else:
                        sb.table("users").insert({
                            "username": username,
                            "password_hash": hash_password(password),
                            "role": "Teacher",
                            "school_id": school_id,
                            "teacher_id": tid
                        }).execute()
                        st.success(f"Teacher added with login: {username}")
                else:
                    st.success("Teacher added (no login account).")
                refresh()
                st.rerun()

        teachers = sb.table("teachers").select("*").eq("school_id", school_id).execute().data or []
        if teachers:
            st.dataframe(pd.DataFrame(teachers), use_container_width=True, hide_index=True)
            # Delete teacher
            tmap = {t["id"]: t["name"] for t in teachers}
            del_tid = st.selectbox("Delete teacher", list(tmap), format_func=lambda i: tmap[i])
            if st.button("Delete Selected Teacher"):
                sb.table("users").delete().eq("teacher_id", del_tid).execute()
                sb.table("teachers").delete().eq("id", del_tid).execute()
                refresh()
                st.success("Teacher deleted.")
                st.rerun()
        else:
            st.info("No teachers yet.")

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
        st.header("📊 Analytics")
        students = load("students", school_id)
        tasks = load("assessment_tasks", school_id)
        scores = load("task_scores", school_id)
        subjects = load("subjects", school_id)
        if not scores or not tasks:
            st.info("Analytics will appear once marks are entered.")
        else:
            sc = pd.DataFrame(scores)
            tk = pd.DataFrame(tasks)[["id", "title", "subject_id", "max_marks", "term", "year", "grade"]]
            sub_map = {s["id"]: s["name"] for s in subjects}
            sc = sc.merge(tk, left_on="task_id", right_on="id", how="left")
            sc["pct"] = (sc["marks"].astype(float) / sc["max_marks"].astype(float) * 100).round(1)
            sc["Subject"] = sc["subject_id"].map(sub_map)

            # Overall metrics
            c1, c2, c3 = st.columns(3)
            c1.metric("Overall Average", f"{sc['pct'].mean():.1f}%")
            c2.metric("Tasks Assessed", len(sc))
            c3.metric("Students with Marks", sc["student_id"].nunique())

            # Subject rankings
            st.subheader("Subject Rankings")
            subj_avg = sc.groupby("Subject")["pct"].mean().sort_values(ascending=False).round(1)
            st.bar_chart(subj_avg)

            # Class comparisons
            st.subheader("Class Comparisons")
            if "grade" in sc.columns:
                class_avg = sc.groupby("grade")["pct"].mean().sort_values(ascending=False).round(1)
                st.bar_chart(class_avg)

            # Trend by term
            st.subheader("Performance Trend by Term")
            if "term" in sc.columns:
                term_avg = sc.groupby("term")["pct"].mean().round(1)
                st.line_chart(term_avg)

            st.caption("Zeraki-style analytics — rankings, class comparisons, and trends.")

    with tabs[6]:
        st.header("💻 Online Classes")
        st.info("Online classes section — add meeting links, recordings, and materials.")
        with st.form("add_online_class"):
            title = st.text_input("Class Title")
            subject = st.text_input("Subject")
            link = st.text_input("Meeting Link (Zoom/Google Meet/etc.)")
            date_time = st.text_input("Date & Time")
            if st.form_submit_button("Add Online Class") and title:
                st.success("Online class feature coming — data will be saved in next update.")
        st.caption("Teachers and students will see upcoming online classes here.")

    with tabs[7]:
        st.header("📅 Timetables")
        tt_tabs = st.tabs(["Class Timetable", "Remedial", "Weekend", "Exam Timetable"])
        with tt_tabs[0]:
            st.subheader("Class Timetable")
            st.info("Add regular class schedule here.")
        with tt_tabs[1]:
            st.subheader("Remedial Timetable")
            st.info("Schedule extra remedial lessons.")
        with tt_tabs[2]:
            st.subheader("Weekend Timetable")
            st.info("Weekend classes and activities.")
        with tt_tabs[3]:
            st.subheader("Exam Timetable")
            st.info("Examination schedule.")

    with tabs[8]:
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
        {"id": "sch001", "name": "njoroge ", "level": "Primary", "code": "GVP", "active": True},
        {"id": "sch002", "name": "tom", "level": "JSS", "code": "SJS", "active": True},
        {"id": "sch003", "name": "nguya", "level": "Senior", "code": "HSS", "active": True},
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
# UI helpers (hero banner, stat cards)
# ---------------------------------------------------------------------------
def hero(title: str, subtitle: str = ""):
    st.markdown(f'<div class="hero"><h1>{title}</h1><p>{subtitle}</p></div>', unsafe_allow_html=True)


def stat_card(label: str, value, icon: str, tone: str) -> str:
    return (f'<div class="stat-card {tone}"><div class="stat-icon">{icon}</div>'
            f'<div><div class="stat-value">{value}</div><div class="stat-label">{label}</div></div></div>')


def class_chips(counts: dict) -> str:
    chips = "".join(
        f'<span class="chip"><b>{html.escape(str(g))}</b><i>{n}</i></span>'
        for g, n in counts.items())
    return f'<div class="chip-row">{chips}</div>'


# ---------------------------------------------------------------------------
# Students: bulk upload, automatic grade classification, class management
# ---------------------------------------------------------------------------
STANDARD_GRADES = (["PP1", "PP2"] + [f"Grade {n}" for n in range(1, 13)]
                   + [f"Form {n}" for n in range(1, 5)])
NO_COL = "— none —"
ALIASES = {
    "name": ["name", "student", "student name", "full name", "fullname", "pupil", "pupil name",
             "learner", "learner name"],
    "grade": ["grade", "class", "form", "level", "std", "standard", "stream", "year"],
    "email": ["email", "e-mail", "email address"],
    "phone": ["phone", "phone number", "mobile", "tel", "telephone", "contact",
              "parent phone", "guardian phone", "parent contact"],
}


def normalize_grade(raw) -> str:
    """'grade7', 'G7', 'Class 7', 'STD 7', '7' -> 'Grade 7'; 'pp 1' -> 'PP1'; 'form 2' -> 'Form 2'."""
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


def grade_sort_key(g: str):
    return (STANDARD_GRADES.index(g) if g in STANDARD_GRADES else len(STANDARD_GRADES), g or "")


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


def render_student_import(school_id: str, students: list):
    msg = st.session_state.pop("import_msg", None)
    if msg:
        st.success(msg)

    st.markdown("Upload your class list. Every learner is sorted into their grade automatically "
                "(`grade7`, `G7`, `Class 7` and `7` all become **Grade 7**), phone numbers are "
                "converted to `+254…` format, and duplicates are caught before anything is saved.")
    template = pd.DataFrame({"Name": ["Jane Wanjiru", "John Otieno"], "Class": ["Grade 7", "Grade 8"],
                             "Phone": ["0712345678", "0723456789"], "Email": ["", ""]})
    st.download_button("⬇️ Download template (CSV)", template.to_csv(index=False).encode(),
                       "students_template.csv", "text/csv")

    up_key = f"stu_upload_{st.session_state.get('upl_n', 0)}"
    f = st.file_uploader("Student list (CSV or Excel)", type=["csv", "xlsx"], key=up_key)
    if not f:
        st.caption("The first row must be the column headings, e.g. Name, Class, Phone, Email.")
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
    mc = st.columns(4)

    def pick(i, label, key):
        idx = cols.index(det[key]) + 1 if det.get(key) in cols else 0
        return mc[i].selectbox(label, [NO_COL] + cols, index=idx, key=f"map_{key}_{up_key}")

    name_col = pick(0, "Student name", "name")
    grade_col = pick(1, "Grade / Class", "grade")
    phone_col = pick(2, "Phone", "phone")
    email_col = pick(3, "Email", "email")
    if name_col == NO_COL:
        st.error("Choose which column holds the student names.")
        return
    default_grade = st.selectbox(
        "Grade for rows that have no grade in the file", ["(leave blank)"] + STANDARD_GRADES,
        key=f"defg_{up_key}")

    def col(c):
        return raw[c] if c != NO_COL else pd.Series([""] * len(raw))

    grades = col(grade_col).map(normalize_grade)
    if default_grade != "(leave blank)":
        grades = grades.where(grades != "", default_grade)
    prev = pd.DataFrame({
        "Import": True,
        "Name": col(name_col).map(tidy_name),
        "Grade": grades,
        "Phone": col(phone_col).map(normalize_phone),
        "Email": col(email_col).astype(str).str.strip(),
    })

    st.markdown("##### 2 · Review and fix")
    extra = sorted({g for g in prev["Grade"] if g and g not in STANDARD_GRADES})
    opts = [""] + STANDARD_GRADES + extra
    sig = f"{f.name}_{f.size}_{name_col}_{grade_col}_{phone_col}_{email_col}_{default_grade}"
    edited = st.data_editor(
        prev, key=f"stu_prev_{sig}", hide_index=True, use_container_width=True,
        height=min(420, 38 * (len(prev) + 1) + 3),
        column_config={
            "Import": st.column_config.CheckboxColumn("Import", width="small"),
            "Name": st.column_config.TextColumn("Name"),
            "Grade": st.column_config.SelectboxColumn("Grade", options=opts),
        })

    chosen = edited[edited["Import"]].copy()
    chosen["Name"] = chosen["Name"].fillna("").astype(str).str.strip()
    no_name = int((chosen["Name"] == "").sum())
    chosen = chosen[chosen["Name"] != ""]
    chosen["Grade"] = chosen["Grade"].fillna("")
    chosen["_key"] = list(zip(chosen["Name"].str.lower(), chosen["Grade"]))
    existing = {(s["name"].strip().lower(), normalize_grade(s.get("grade")))
                for s in students if s.get("name")}
    dup_file = chosen.duplicated("_key")
    in_system = chosen["_key"].isin(existing)
    skip_existing = st.checkbox("Skip students already in the system (same name and grade)", True)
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
        counts = ready["Grade"].replace("", "Unassigned").value_counts()
        counts = {g: int(counts[g]) for g in sorted(counts.index, key=grade_sort_key)}
        st.markdown(class_chips(counts), unsafe_allow_html=True)

    if st.button(f"✅ Import {len(ready)} students", type="primary", disabled=len(ready) == 0):
        records = [{"id": uuid.uuid4().hex[:10], "school_id": school_id, "name": r.Name,
                    "grade": r.Grade, "email": r.Email, "phone": r.Phone}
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
            refresh()
        if done == len(records):
            st.session_state["import_msg"] = f"Imported {done} students into {ready['Grade'].replace('', 'Unassigned').nunique()} class(es)."
            st.session_state["upl_n"] = st.session_state.get("upl_n", 0) + 1
            st.rerun()
        elif done:
            st.warning(f"Imported {done} of {len(records)}. Upload the file again - students "
                       "already added will be skipped.")


def _students_list(school_id: str, students: list):
    if not students:
        st.info("No students yet. Use **Bulk upload** to add a whole class list, or add one below.")
    else:
        df = pd.DataFrame(students)
        for c in ("grade", "phone", "email"):
            if c not in df:
                df[c] = ""
        df["grade"] = df["grade"].fillna("")
        df["_o"] = df["grade"].map(lambda g: grade_sort_key(normalize_grade(g))[0])
        grades = sorted({g for g in df["grade"] if g}, key=lambda g: grade_sort_key(normalize_grade(g)))
        f1, f2 = st.columns([1, 2])
        pick_g = f1.selectbox("Class", ["All classes"] + grades, key="stu_filter")
        q = f2.text_input("Search by name or phone", key="stu_search")
        if pick_g != "All classes":
            df = df[df["grade"] == pick_g]
        if q.strip():
            ql = q.strip().lower()
            df = df[df["name"].str.lower().str.contains(ql, na=False)
                    | df["phone"].fillna("").str.contains(ql, na=False)]
        df = df.sort_values(["_o", "grade", "name"])
        st.caption(f"Showing {len(df)} of {len(students)} students")
        st.dataframe(df[["name", "grade", "phone", "email"]].rename(columns=str.title),
                     use_container_width=True, hide_index=True)

    with st.expander("➕ Add one student"):
        with st.form("add_student", clear_on_submit=True):
            c1, c2 = st.columns(2)
            name = c1.text_input("Name")
            grade = c2.selectbox("Grade", [""] + STANDARD_GRADES)
            phone = c1.text_input("Phone")
            email = c2.text_input("Email")
            if st.form_submit_button("Add student") and name.strip():
                res = safe(lambda: sb.table("students").insert({
                    "id": uuid.uuid4().hex[:10], "school_id": school_id, "name": tidy_name(name),
                    "grade": grade, "email": email.strip(), "phone": normalize_phone(phone),
                }).execute(), "Could not add student")
                if res is not None:
                    refresh()
                    st.rerun()

    if students:
        with st.expander("🗑️ Remove students"):
            label = {s["id"]: f"{s['name']} ({s.get('grade') or 'no grade'})" for s in students}
            gone = st.multiselect("Students to remove", list(label), format_func=lambda i: label[i])
            if gone and st.checkbox("Yes, remove them permanently", key="rm_ok") and st.button("Remove"):
                if safe(lambda: sb.table("students").delete().in_("id", gone).execute(),
                        "Could not remove students") is not None:
                    refresh()
                    st.rerun()


def _students_classes(school_id: str, students: list):
    if not students:
        st.info("Add or upload students first.")
        return
    counts: dict = {}
    for s in students:
        g = (s.get("grade") or "").strip() or "Unassigned"
        counts[g] = counts.get(g, 0) + 1
    counts = {g: counts[g] for g in sorted(counts, key=lambda g: grade_sort_key(normalize_grade(g)
                                                                                 if g != "Unassigned" else ""))}
    st.markdown("##### Class sizes")
    st.markdown(class_chips(counts), unsafe_allow_html=True)

    st.markdown("##### Move students to another class")
    with st.form("move_students"):
        label = {s["id"]: f"{s['name']} ({s.get('grade') or 'no grade'})" for s in students}
        ids = st.multiselect("Students", list(label), format_func=lambda i: label[i])
        target = st.selectbox("Move to", STANDARD_GRADES)
        if st.form_submit_button("Move") and ids:
            if safe(lambda: sb.table("students").update({"grade": target}).in_("id", ids).execute(),
                    "Could not move students") is not None:
                refresh()
                st.rerun()

    st.markdown("##### Tidy existing grade names")
    changes = [(s["id"], s["name"], s.get("grade") or "", normalize_grade(s.get("grade")))
               for s in students if normalize_grade(s.get("grade")) != (s.get("grade") or "")]
    if not changes:
        st.success("All grade names are already in the standard format.")
    else:
        st.dataframe(pd.DataFrame(changes, columns=["id", "Student", "Current", "Standard"])
                     .drop(columns="id"), use_container_width=True, hide_index=True)
        st.caption("Class streams such as '7A' or '7 East' are folded into the grade (Grade 7).")
        if st.button(f"Standardise {len(changes)} grade name(s)"):
            by_new: dict = {}
            for sid, _, _, new in changes:
                by_new.setdefault(new, []).append(sid)
            ok = True
            for new, ids in by_new.items():
                ok &= safe(lambda: sb.table("students").update({"grade": new}).in_("id", ids).execute(),
                           "Could not update grades") is not None
            refresh()
            if ok:
                st.rerun()

    with st.expander("⚠️ Remove a whole class (e.g. to undo a wrong import)"):
        g = st.selectbox("Class", list(counts), key="rm_class")
        n = counts[g]
        st.warning(f"This permanently deletes {n} student(s) in '{g}'.")
        if st.checkbox("I understand", key="rm_class_ok") and st.button(f"Delete {n} students"):
            q = sb.table("students").delete().eq("school_id", school_id)
            q = q.eq("grade", "") if g == "Unassigned" else q.eq("grade", g)
            if safe(lambda: q.execute(), "Could not delete class") is not None:
                refresh()
                st.rerun()


def render_students(school_id: str):
    students = load("students", school_id)
    tabs = st.tabs(["👩‍🎓 All students", "⬆️ Bulk upload", "🏷️ Classes"])
    with tabs[0]:
        _students_list(school_id, students)
    with tabs[1]:
        render_student_import(school_id, students)
    with tabs[2]:
        _students_classes(school_id, students)


# ---------------------------------- Dashboard --------------------------------
def render_dashboard(school_id: str):
    students = load("students", school_id)
    teachers = load("teachers", school_id)
    subjects = load("subjects", school_id)
    tasks = load("assessment_tasks", school_id)
    groups = load("project_groups", school_id)

    counts: dict = {}
    for s in students:
        g = normalize_grade(s.get("grade")) or "Unassigned"
        counts[g] = counts.get(g, 0) + 1
    counts = {g: counts[g] for g in sorted(counts, key=lambda g: grade_sort_key("" if g == "Unassigned" else g))}

    cards = [("Students", len(students), "🎓", "blue"), ("Teachers", len(teachers), "👩‍🏫", "green"),
             ("Classes", len([g for g in counts if g != "Unassigned"]), "🏷️", "amber"),
             ("Assessment tasks", len(tasks), "📝", "violet")]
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

hero("🏫 School Management System", f"Welcome back, {user['username']} · your data is stored securely in the cloud")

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
    st.markdown(f'<span class="badge">🏫 {html.escape(school[0]["name"])} · {html.escape(school[0]["level"])}</span>', unsafe_allow_html=True)

    tabs = st.tabs(["🏠 Dashboard", "🎓 Students", "👩‍🏫 Teachers", "🗓️ Attendance", "📝 Grades", "💬 SMS"])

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
