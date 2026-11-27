"""Multi-School Management System (Streamlit).

Run with:  streamlit run app.py

NOTE: data lives in st.session_state, so it is per-browser-session and is lost
on refresh. Swap the `new_store` / `add_row` / `upsert` helpers for a database
(SQLite, Postgres, ...) when you need persistence.
"""
import hashlib
import hmac
import os
import re
import uuid
from datetime import date, time
from functools import reduce

import pandas as pd
import streamlit as st

# set_page_config must be the first Streamlit call
st.set_page_config(page_title="School Management System", layout="wide", page_icon="🏫")

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
SCHEMAS = {
    "students": ["id", "name", "grade", "email"],
    "teachers": ["id", "name", "subject", "email"],
    "classes": ["id", "name", "subject", "teacher_id"],
    "attendance": ["id", "student_id", "class_id", "date", "status"],
    "grades": ["id", "student_id", "class_id", "score", "term"],
    "timetable": ["id", "class_id", "day", "start_time", "end_time", "room"],
    "materials": ["id", "class_id", "title", "type", "link", "uploaded"],
}

SUBJECTS = {
    "Primary": ["English", "Mathematics", "Science", "Social Studies", "Creative Arts", "Physical Education", "Religious Education"],
    "JSS": ["English", "Mathematics", "Basic Science", "Basic Technology", "Social Studies", "Business Studies", "Civic Education", "French", "Computer Studies", "Physical Education"],
    "Senior": ["English", "Mathematics", "Physics", "Chemistry", "Biology", "Economics", "Government", "Literature", "Geography", "Computer Science", "Further Mathematics", "Agricultural Science"],
}
GRADES = {
    "Primary": [f"Grade {i}" for i in range(1, 7)],
    "JSS": [f"JSS {i}" for i in range(1, 4)],
    "Senior": [f"SS {i}" for i in range(1, 4)],
}
LEVELS = list(SUBJECTS)
DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]
STATUSES = ["Present", "Absent", "Late"]
TERMS = ["Term 1", "Term 2", "Term 3"]
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


# ---------------------------------------------------------------------------
# Security helpers
# ---------------------------------------------------------------------------
def hash_password(password: str, salt: str | None = None) -> str:
    salt = salt or os.urandom(16).hex()
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 120_000).hex()
    return f"{salt}${digest}"


def verify_password(password: str, stored: str) -> bool:
    salt, _ = stored.split("$", 1)
    return hmac.compare_digest(hash_password(password, salt), stored)


# ---------------------------------------------------------------------------
# Data helpers
# ---------------------------------------------------------------------------
def new_id(prefix: str = "") -> str:
    return prefix + uuid.uuid4().hex[:8]


def df_of(table: str, rows: list[dict] | None = None) -> pd.DataFrame:
    return pd.DataFrame(rows or [], columns=SCHEMAS[table])


def new_store(students=None, teachers=None, classes=None) -> dict:
    """A fresh per-school data store; every table has a fixed schema."""
    store = {t: df_of(t) for t in SCHEMAS}
    store["students"], store["teachers"], store["classes"] = (
        df_of("students", students), df_of("teachers", teachers), df_of("classes", classes),
    )
    return store


def add_row(data: dict, table: str, row: dict) -> None:
    row_df = pd.DataFrame([row], columns=SCHEMAS[table])
    df = data[table]
    data[table] = row_df if df.empty else pd.concat([df, row_df], ignore_index=True)


def upsert(data: dict, table: str, keys: list[str], row: dict) -> None:
    """Update the row matching `keys` if it exists, otherwise insert it."""
    df = data[table]
    if not df.empty:
        mask = reduce(lambda a, b: a & b, [df[k] == row[k] for k in keys])
        if mask.any():
            for col, val in row.items():
                if col != "id":
                    df.loc[mask, col] = val
            return
    add_row(data, table, {"id": new_id(), **row})


def init_data() -> None:
    ss = st.session_state
    if "schools" not in ss:
        ss.schools = pd.DataFrame([
            {"id": "sch001", "name": "Green Valley Primary", "level": "Primary", "code": "GVP", "active": True},
            {"id": "sch002", "name": "Sunrise JSS", "level": "JSS", "code": "SJS", "active": True},
            {"id": "sch003", "name": "Hilltop Senior School", "level": "Senior", "code": "HSS", "active": True},
        ])
    if "users" not in ss:
        ss.users = {
            "superadmin": {"pw": hash_password("super123"), "role": "SuperAdmin", "school_id": None},
            "admin_primary": {"pw": hash_password("admin123"), "role": "SchoolAdmin", "school_id": "sch001"},
            "admin_jss": {"pw": hash_password("admin123"), "role": "SchoolAdmin", "school_id": "sch002"},
            "admin_senior": {"pw": hash_password("admin123"), "role": "SchoolAdmin", "school_id": "sch003"},
            # teacher_id links the login to a teacher record so they only see their own classes
            "teacher1": {"pw": hash_password("teach123"), "role": "Teacher", "school_id": "sch001", "teacher_id": "t001"},
        }
    if "school_data" not in ss:
        ss.school_data = {
            "sch001": new_store(
                students=[
                    {"id": "s001", "name": "Emma Brown", "grade": "Grade 3", "email": "emma@gvp.edu"},
                    {"id": "s002", "name": "Liam Davis", "grade": "Grade 5", "email": "liam@gvp.edu"},
                ],
                teachers=[{"id": "t001", "name": "Ms. Grace", "subject": "English", "email": "grace@gvp.edu"}],
                classes=[{"id": "c001", "name": "English 3A", "subject": "English", "teacher_id": "t001"}],
            ),
            "sch002": new_store(
                students=[{"id": "s003", "name": "Noah Wilson", "grade": "JSS 2", "email": "noah@sjs.edu"}],
                teachers=[{"id": "t002", "name": "Mr. Paul", "subject": "Mathematics", "email": "paul@sjs.edu"}],
                classes=[{"id": "c002", "name": "Math JSS2", "subject": "Mathematics", "teacher_id": "t002"}],
            ),
            "sch003": new_store(
                students=[{"id": "s004", "name": "Olivia Taylor", "grade": "SS 2", "email": "olivia@hss.edu"}],
                teachers=[{"id": "t003", "name": "Dr. Helen", "subject": "Physics", "email": "helen@hss.edu"}],
                classes=[{"id": "c003", "name": "Physics SS2", "subject": "Physics", "teacher_id": "t003"}],
            ),
        }


# ---------------------------------------------------------------------------
# UI helpers
# ---------------------------------------------------------------------------
def flash(msg: str, kind: str = "success") -> None:
    """Queue a message that survives st.rerun() (otherwise it is never seen)."""
    st.session_state.setdefault("_flash", []).append((kind, msg))


def show_flash() -> None:
    for kind, msg in st.session_state.pop("_flash", []):
        getattr(st, kind)(msg)


def pick(label: str, df: pd.DataFrame, key: str, fmt=None):
    """Selectbox that returns a record *id* (safe with duplicate names)."""
    labels = {r["id"]: (fmt(r) if fmt else r["name"]) for _, r in df.iterrows()}
    return st.selectbox(label, list(labels), format_func=labels.get, key=key)


def readable(df: pd.DataFrame, data: dict) -> pd.DataFrame:
    """Swap id columns for human-readable names for display."""
    out = df.copy()
    for col, table, new in [("student_id", "students", "student"),
                            ("class_id", "classes", "class"),
                            ("teacher_id", "teachers", "teacher")]:
        if col in out.columns:
            names = dict(zip(data[table]["id"], data[table]["name"]))
            out[new] = out[col].map(names).fillna("—")
            out = out.drop(columns=[col])
    return out.drop(columns=["id"], errors="ignore")


def show_table(df: pd.DataFrame, data: dict, empty_msg: str = "Nothing here yet.", **kwargs) -> None:
    if df.empty:
        st.caption(empty_msg)
    else:
        st.dataframe(readable(df, data), width="stretch", hide_index=True, **kwargs)


def valid_email(email: str) -> bool:
    return not email or bool(EMAIL_RE.match(email))


def overlaps(s1: str, e1: str, s2: str, e2: str) -> bool:
    return s1 < e2 and s2 < e1  # "HH:MM" strings compare correctly


st.markdown("""
<style>
    .main { background-color: #f8fafc; }
    h1, h2, h3 { color: #1e3a5f; }
    [data-testid="stMetric"] { background: white; padding: 15px; border-radius: 10px; box-shadow: 0 1px 4px rgba(0,0,0,0.08); }
    .stButton>button, .stFormSubmitButton>button { background-color: #2563eb; color: white; border-radius: 8px; border: none; }
    .stButton>button:hover, .stFormSubmitButton>button:hover { background-color: #1d4ed8; color: white; }
</style>
""", unsafe_allow_html=True)

init_data()

# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------
st.session_state.setdefault("logged_in", False)
st.session_state.setdefault("user", None)


def school_is_active(school_id) -> bool:
    row = st.session_state.schools[st.session_state.schools["id"] == school_id]
    return bool(row["active"].iloc[0]) if not row.empty else False


if not st.session_state.logged_in:
    st.title("🏫 Multi-School Management System")
    st.markdown("### Host / School Login")
    _, col, _ = st.columns([1, 2, 1])
    with col:
        with st.form("login"):
            username = st.text_input("Username").strip()
            password = st.text_input("Password", type="password")
            if st.form_submit_button("Login", width="stretch"):
                account = st.session_state.users.get(username)
                if not account or not verify_password(password, account["pw"]):
                    st.error("Invalid credentials")
                elif account["school_id"] and not school_is_active(account["school_id"]):
                    st.error("This school's account is currently deactivated. Contact the host.")
                else:
                    st.session_state.logged_in = True
                    st.session_state.user = {"username": username, **account}
                    st.rerun()
        with st.expander("Demo accounts"):
            st.markdown(
                "Super Admin: `superadmin` / `super123`  \n"
                "Primary Admin: `admin_primary` / `admin123`  \n"
                "JSS Admin: `admin_jss` / `admin123`  \n"
                "Senior Admin: `admin_senior` / `admin123`  \n"
                "Teacher: `teacher1` / `teach123`"
            )
    st.stop()

user = st.session_state.user
role = user["role"]
school_id = user.get("school_id")

with st.sidebar:
    st.markdown(f"### {user['username']}")
    st.caption(f"Role: **{role}**")
    if school_id:
        st.caption(f"School: **{st.session_state.schools.loc[st.session_state.schools['id'] == school_id, 'name'].iloc[0]}**")
    if st.button("Logout", width="stretch"):
        st.session_state.logged_in = False
        st.session_state.user = None
        st.rerun()

st.title("🏫 School Management System")
show_flash()


# ===========================================================================
# SUPER ADMIN
# ===========================================================================
def render_superadmin() -> None:
    ss = st.session_state
    st.header("Host Control Panel")
    tab_schools, tab_admins = st.tabs(["Schools", "School Admins"])

    with tab_schools:
        st.subheader("Registered Schools")
        st.dataframe(ss.schools.drop(columns=["id"]), width="stretch", hide_index=True)

        with st.expander("Activate / deactivate a school"):
            sid = pick("School", ss.schools, "toggle_school")
            is_active = bool(ss.schools.loc[ss.schools["id"] == sid, "active"].iloc[0])
            if st.button("Deactivate" if is_active else "Activate"):
                ss.schools.loc[ss.schools["id"] == sid, "active"] = not is_active
                flash(f"School {'deactivated' if is_active else 'activated'}.")
                st.rerun()

        st.subheader("Register New School")
        with st.form("new_school", clear_on_submit=True):
            name = st.text_input("School Name").strip()
            level = st.selectbox("Level", LEVELS)
            code = st.text_input("School Code (short)").strip().upper()
            if st.form_submit_button("Register School"):
                if not name or not code:
                    st.error("Name and code are required.")
                elif (ss.schools["name"].str.lower() == name.lower()).any():
                    st.error("A school with that name already exists.")
                elif (ss.schools["code"] == code).any():
                    st.error("That school code is already taken.")
                else:
                    sid = new_id("sch")
                    ss.schools = pd.concat(
                        [ss.schools, pd.DataFrame([{"id": sid, "name": name, "level": level, "code": code, "active": True}])],
                        ignore_index=True,
                    )
                    ss.school_data[sid] = new_store()
                    flash(f"School '{name}' registered.")
                    st.rerun()

    with tab_admins:
        st.subheader("Create School Admin Account")
        with st.form("new_admin", clear_on_submit=True):
            uname = st.text_input("Username").strip()
            pwd = st.text_input("Password", type="password")
            sid = pick("Assign to School", ss.schools, "admin_school")
            if st.form_submit_button("Create Admin"):
                if not uname or not pwd:
                    st.error("Username and password are required.")
                elif uname in ss.users:
                    st.error("That username is already taken.")
                elif len(pwd) < 8:
                    st.error("Password must be at least 8 characters.")
                else:
                    ss.users[uname] = {"pw": hash_password(pwd), "role": "SchoolAdmin", "school_id": sid}
                    flash(f"Admin '{uname}' created.")
                    st.rerun()

        st.markdown("**Existing Users**")
        school_names = dict(zip(ss.schools["id"], ss.schools["name"]))
        st.dataframe(
            pd.DataFrame([
                {"username": k, "role": v["role"], "school": school_names.get(v["school_id"], "—")}
                for k, v in ss.users.items()
            ]),
            width="stretch", hide_index=True,
        )


# ===========================================================================
# SCHOOL ADMIN / TEACHER
# ===========================================================================
def my_classes(data: dict) -> pd.DataFrame:
    """Admins see every class; teachers only the classes assigned to them."""
    classes = data["classes"]
    if role == "Teacher":
        return classes[classes["teacher_id"] == user.get("teacher_id")]
    return classes


def only_mine(df: pd.DataFrame, classes: pd.DataFrame) -> pd.DataFrame:
    return df[df["class_id"].isin(classes["id"])]


def render_dashboard(data: dict, classes: pd.DataFrame) -> None:
    st.header("Dashboard")
    att, grd = only_mine(data["attendance"], classes), only_mine(data["grades"], classes)
    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("Students", len(data["students"]))
    c2.metric("Teachers", len(data["teachers"]))
    c3.metric("Classes", len(classes))
    c4.metric("Attendance rate", f"{(att['status'] != 'Absent').mean() * 100:.0f}%" if not att.empty else "—")
    c5.metric("Average score", f"{grd['score'].astype(float).mean():.1f}" if not grd.empty else "—")

    left, right = st.columns(2)
    with left:
        st.subheader("Students per grade")
        if data["students"].empty:
            st.caption("No students yet.")
        else:
            st.bar_chart(data["students"]["grade"].value_counts())
    with right:
        st.subheader("Attendance breakdown")
        if att.empty:
            st.caption("No attendance recorded yet.")
        else:
            st.bar_chart(att["status"].value_counts())


def render_students(data: dict, level: str) -> None:
    st.header("Students")
    with st.form("add_student", clear_on_submit=True):
        c1, c2, c3 = st.columns(3)
        name = c1.text_input("Name").strip()
        grade = c2.selectbox("Grade", GRADES[level])
        email = c3.text_input("Email").strip()
        if st.form_submit_button("Add Student"):
            students = data["students"]
            if not name:
                st.error("Name is required.")
            elif not valid_email(email):
                st.error("Enter a valid email address.")
            elif ((students["name"].str.lower() == name.lower()) & (students["grade"] == grade)).any():
                st.error("A student with that name already exists in this grade.")
            else:
                add_row(data, "students", {"id": new_id("s"), "name": name, "grade": grade, "email": email})
                flash(f"Added {name}.")
                st.rerun()

    search = st.text_input("Search students", placeholder="Name, grade or email")
    df = data["students"]
    if search and not df.empty:
        mask = df.astype(str).apply(lambda col: col.str.contains(search, case=False)).any(axis=1)
        df = df[mask]
    show_table(df, data, "No students found.")
    if not df.empty:
        st.download_button("Download CSV", df.drop(columns=["id"]).to_csv(index=False), "students.csv", "text/csv")


def render_teachers_classes(data: dict, subjects: list[str]) -> None:
    st.header("Teachers & Classes")
    col1, col2 = st.columns(2)
    is_admin = role == "SchoolAdmin"

    with col1:
        st.subheader("Teachers")
        if is_admin:
            with st.form("add_teacher", clear_on_submit=True):
                name = st.text_input("Teacher Name").strip()
                subject = st.selectbox("Subject", subjects)
                email = st.text_input("Email").strip()
                if st.form_submit_button("Add Teacher"):
                    if not name:
                        st.error("Name is required.")
                    elif not valid_email(email):
                        st.error("Enter a valid email address.")
                    else:
                        add_row(data, "teachers", {"id": new_id("t"), "name": name, "subject": subject, "email": email})
                        flash(f"Added {name}.")
                        st.rerun()
        show_table(data["teachers"], data, "No teachers yet.")

    with col2:
        st.subheader("Classes")
        if is_admin:
            with st.form("add_class", clear_on_submit=True):
                name = st.text_input("Class Name").strip()
                subject = st.selectbox("Subject", subjects, key="class_subject")
                teacher_ids = [None] + data["teachers"]["id"].tolist()
                tnames = dict(zip(data["teachers"]["id"], data["teachers"]["name"]))
                teacher_id = st.selectbox("Teacher", teacher_ids, format_func=lambda i: tnames.get(i, "Unassigned"))
                if st.form_submit_button("Add Class"):
                    if not name:
                        st.error("Class name is required.")
                    elif (data["classes"]["name"].str.lower() == name.lower()).any():
                        st.error("A class with that name already exists.")
                    else:
                        add_row(data, "classes", {"id": new_id("c"), "name": name, "subject": subject, "teacher_id": teacher_id})
                        flash(f"Added class {name}.")
                        st.rerun()
        show_table(data["classes"], data, "No classes yet.")


def render_timetable(data: dict, classes: pd.DataFrame) -> None:
    st.header("Timetable")
    if classes.empty:
        st.info("No classes available." if role == "Teacher" else "Add a class first.")
        return

    with st.form("add_tt", clear_on_submit=True):
        c1, c2 = st.columns(2)
        class_id = pick("Class", classes, "tt_class")
        day = c2.selectbox("Day", DAYS)
        c3, c4, c5 = st.columns(3)
        start = c3.time_input("Start", time(8, 0))
        end = c4.time_input("End", time(9, 0))
        room = c5.text_input("Room").strip()
        if st.form_submit_button("Add Slot"):
            s, e = start.strftime("%H:%M"), end.strftime("%H:%M")
            tt, all_classes = data["timetable"], data["classes"]
            teacher_of = dict(zip(all_classes["id"], all_classes["teacher_id"]))
            clash = None
            for _, slot in tt[tt["day"] == day].iterrows():
                if not overlaps(s, e, slot["start_time"], slot["end_time"]):
                    continue
                if room and str(slot["room"]).lower() == room.lower():
                    clash = f"Room {room} is already booked then."
                elif slot["class_id"] == class_id:
                    clash = "This class already has a slot at that time."
                elif teacher_of.get(slot["class_id"]) and teacher_of.get(slot["class_id"]) == teacher_of.get(class_id):
                    clash = "That teacher is already teaching another class then."
                if clash:
                    break
            if e <= s:
                st.error("End time must be after start time.")
            elif clash:
                st.error(clash)
            else:
                add_row(data, "timetable", {"id": new_id(), "class_id": class_id, "day": day,
                                            "start_time": s, "end_time": e, "room": room})
                flash("Slot added.")
                st.rerun()

    tt = only_mine(data["timetable"], classes)
    if not tt.empty:
        tt = tt.assign(_d=pd.Categorical(tt["day"], DAYS, ordered=True)).sort_values(["_d", "start_time"]).drop(columns="_d")
    show_table(tt, data, "No timetable slots yet.")


def render_materials(data: dict, classes: pd.DataFrame) -> None:
    st.header("Online Learning Materials")
    if classes.empty:
        st.info("No classes available." if role == "Teacher" else "Add a class first.")
        return

    with st.form("add_mat", clear_on_submit=True):
        class_id = pick("Class", classes, "mat_class")
        title = st.text_input("Title").strip()
        mtype = st.selectbox("Type", ["PDF", "Video", "Link", "Document"])
        link = st.text_input("Link (https://...)").strip()
        if st.form_submit_button("Add Material"):
            if not title:
                st.error("Title is required.")
            elif link and not link.lower().startswith(("http://", "https://")):
                st.error("Link must start with http:// or https://")
            else:
                add_row(data, "materials", {"id": new_id(), "class_id": class_id, "title": title,
                                            "type": mtype, "link": link, "uploaded": str(date.today())})
                flash("Material added.")
                st.rerun()

    show_table(only_mine(data["materials"], classes), data, "No materials yet.",
               column_config={"link": st.column_config.LinkColumn("link")})


def render_attendance(data: dict, classes: pd.DataFrame) -> None:
    st.header("Attendance")
    if data["students"].empty or classes.empty:
        st.info("You need at least one student and one class to take attendance.")
        return

    # Selectors sit outside the form so the roll below refreshes when they change.
    c1, c2, c3 = st.columns(3)
    with c1:
        class_id = pick("Class", classes, "att_class")
    adate = c2.date_input("Date", date.today(), key="att_date")
    grades = ["All"] + sorted(data["students"]["grade"].unique())
    grade = c3.selectbox("Grade filter", grades, key="att_grade")

    roll = data["students"] if grade == "All" else data["students"][data["students"]["grade"] == grade]
    existing = data["attendance"]
    existing = existing[(existing["class_id"] == class_id) & (existing["date"] == str(adate))]
    prior = dict(zip(existing["student_id"], existing["status"]))
    editor_df = pd.DataFrame({
        "student_id": roll["id"].values,
        "Student": roll["name"].values,
        "Grade": roll["grade"].values,
        "Status": [prior.get(i, "Present") for i in roll["id"]],
    })

    with st.form("att_form"):
        edited = st.data_editor(
            editor_df, hide_index=True, width="stretch", disabled=["Student", "Grade"],
            column_order=["Student", "Grade", "Status"],
            column_config={"Status": st.column_config.SelectboxColumn("Status", options=STATUSES, required=True)},
            key=f"att_{class_id}_{adate}_{grade}",
        )
        if st.form_submit_button("Save attendance"):
            for _, r in edited.iterrows():
                upsert(data, "attendance", ["student_id", "class_id", "date"],
                       {"student_id": r["student_id"], "class_id": class_id, "date": str(adate), "status": r["Status"]})
            flash(f"Attendance saved for {len(edited)} students.")
            st.rerun()

    st.subheader("History")
    show_table(only_mine(data["attendance"], classes).sort_values("date", ascending=False),
               data, "No attendance recorded yet.")


def render_grades(data: dict, classes: pd.DataFrame) -> None:
    st.header("Grades")
    if data["students"].empty or classes.empty:
        st.info("You need at least one student and one class to record grades.")
        return

    with st.form("grade_form", clear_on_submit=True):
        c1, c2 = st.columns(2)
        with c1:
            student_id = pick("Student", data["students"], "g_student", lambda r: f"{r['name']} ({r['grade']})")
        with c2:
            class_id = pick("Class", classes, "g_class")
        c3, c4 = st.columns(2)
        score = c3.number_input("Score", 0.0, 100.0, 75.0, step=0.5)
        term = c4.selectbox("Term", TERMS)
        if st.form_submit_button("Save Grade"):
            # re-entering the same student/class/term updates it instead of duplicating
            upsert(data, "grades", ["student_id", "class_id", "term"],
                   {"student_id": student_id, "class_id": class_id, "score": score, "term": term})
            flash("Grade saved.")
            st.rerun()

    grades = only_mine(data["grades"], classes)
    show_table(grades, data, "No grades recorded yet.")
    if not grades.empty:
        grades = grades.assign(score=grades["score"].astype(float))
        st.subheader("Class averages")
        summary = grades.groupby(["class_id", "term"])["score"].agg(["mean", "min", "max", "count"]).round(1).reset_index()
        show_table(summary.rename(columns={"mean": "average", "count": "students"}), data)


def render_school() -> None:
    if not school_id or school_id not in st.session_state.school_data:
        st.error("No school assigned to this account.")
        st.stop()

    data = st.session_state.school_data[school_id]
    info = st.session_state.schools[st.session_state.schools["id"] == school_id].iloc[0]
    level = info["level"]
    classes = my_classes(data)

    st.caption(f"**{info['name']}** · Level: {level}")
    if role == "Teacher" and not user.get("teacher_id"):
        st.warning("Your account isn't linked to a teacher record yet, so no classes are shown.")

    tabs = st.tabs(["Dashboard", "Students", "Teachers & Classes", "Timetable", "Materials", "Attendance", "Grades"])
    with tabs[0]:
        render_dashboard(data, classes)
    with tabs[1]:
        render_students(data, level)
    with tabs[2]:
        render_teachers_classes(data, SUBJECTS[level])
    with tabs[3]:
        render_timetable(data, classes)
    with tabs[4]:
        render_materials(data, classes)
    with tabs[5]:
        render_attendance(data, classes)
    with tabs[6]:
        render_grades(data, classes)


if role == "SuperAdmin":
    render_superadmin()
else:
    render_school()
