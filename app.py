"""Multi-School Management System (Streamlit).

Run with:  streamlit run app.py

NOTE: data lives in st.session_state, so it is per-browser-session and is lost
on refresh. Swap the `new_store` / `add_row` / `upsert` helpers for a database
(SQLite, Postgres, ...) when you need persistence.
"""
import hashlib
import hmac
import io
import os
import re
import smtplib
import uuid
from datetime import date, time
from email.mime.text import MIMEText
from functools import reduce
from pathlib import Path
from xml.sax.saxutils import escape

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
    # KNEC school-based assessment (SBA) projects
    "tasks": ["id", "class_id", "title", "description", "max_marks", "term"],
    "task_scores": ["id", "task_id", "student_id", "score", "remarks"],
    "evidence": ["id", "task_id", "student_id", "kind", "filename", "path", "caption", "uploaded"],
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

# KNEC 8-level achievement scale: (minimum %, level, points, descriptor)
ACHIEVEMENT_LEVELS = [
    (90, "EE1", 8, "Exceptional"), (75, "EE2", 7, "Very Good"),
    (58, "ME1", 6, "Good"), (41, "ME2", 5, "Fair"),
    (31, "AE1", 4, "Needs Improvement"), (21, "AE2", 3, "Below Average"),
    (11, "BE1", 2, "Well Below Average"), (0, "BE2", 1, "Minimal"),
]
IMAGE_EXT = ["jpg", "jpeg", "png", "webp"]
VIDEO_EXT = ["mp4", "mov", "webm", "m4v"]
MAX_UPLOAD_MB = 200  # matches Streamlit's default server.maxUploadSize
UPLOAD_DIR = Path("uploads")

# Host contact details
HOST_EMAIL = os.getenv("HOST_EMAIL", "thonasic@gmail.com")
HOST_WHATSAPP = os.getenv("HOST_WHATSAPP", "254732958817")  # without +
SMTP_SERVER = os.getenv("SMTP_SERVER", "smtp.gmail.com")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER = os.getenv("SMTP_USER", "")
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
# Optional: CallMeBot API key for WhatsApp (get free at callmebot.com)
CALLMEBOT_APIKEY = os.getenv("CALLMEBOT_APIKEY", "")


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
    if "registration_requests" not in ss:
        ss.registration_requests = []  # list of dicts: id, school_name, level, contact_name, contact_email, phone, message, status, date


def send_registration_email(request: dict) -> bool:
    """Send email notification to host about a new school registration request."""
    if not SMTP_USER or not SMTP_PASSWORD:
        return False
    try:
        body = f"""New School Registration Request

School Name: {request['school_name']}
Level: {request['level']}
Contact Name: {request['contact_name']}
Contact Email: {request['contact_email']}
Phone: {request.get('phone', 'N/A')}
Message: {request.get('message', 'N/A')}
Submitted: {request['date']}

Log in as Super Admin to approve or reject this request.
"""
        msg = MIMEText(body)
        msg["Subject"] = f"New School Registration Request: {request['school_name']}"
        msg["From"] = SMTP_USER
        msg["To"] = HOST_EMAIL

        with smtplib.SMTP(SMTP_SERVER, SMTP_PORT) as server:
            server.starttls()
            server.login(SMTP_USER, SMTP_PASSWORD)
            server.send_message(msg)
        return True
    except Exception:
        return False


def send_whatsapp_notification(request: dict) -> bool:
    """Send WhatsApp notification via CallMeBot (free)."""
    if not CALLMEBOT_APIKEY:
        return False
    try:
        import urllib.parse
        import urllib.request
        text = (
            f"New School Request\n"
            f"School: {request['school_name']}\n"
            f"Level: {request['level']}\n"
            f"Contact: {request['contact_name']}\n"
            f"Email: {request['contact_email']}\n"
            f"Phone: {request.get('phone', 'N/A')}"
        )
        url = (
            f"https://api.callmebot.com/whatsapp.php"
            f"?phone={HOST_WHATSAPP}"
            f"&text={urllib.parse.quote(text)}"
            f"&apikey={CALLMEBOT_APIKEY}"
        )
        urllib.request.urlopen(url, timeout=10)
        return True
    except Exception:
        return False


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


def performance_level(pct: float) -> tuple[str, int, str]:
    for floor, code, points, descriptor in ACHIEVEMENT_LEVELS:
        if pct >= floor:
            return code, points, descriptor
    return ACHIEVEMENT_LEVELS[-1][1:]


def safe_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", name)[-80:]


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

    # Public school registration request
    st.markdown("---")
    st.subheader("Request to Register Your School")
    with st.form("school_request", clear_on_submit=True):
        c1, c2 = st.columns(2)
        school_name = c1.text_input("School Name")
        level = c2.selectbox("School Level", LEVELS)
        contact_name = c1.text_input("Your Name")
        contact_email = c2.text_input("Your Email")
        phone = st.text_input("Phone Number (optional)")
        message = st.text_area("Additional Message (optional)")
        if st.form_submit_button("Submit Registration Request"):
            if not school_name or not contact_name or not contact_email:
                st.error("School name, your name, and email are required.")
            elif not valid_email(contact_email):
                st.error("Please enter a valid email address.")
            else:
                req = {
                    "id": new_id("req"),
                    "school_name": school_name,
                    "level": level,
                    "contact_name": contact_name,
                    "contact_email": contact_email,
                    "phone": phone,
                    "message": message,
                    "status": "Pending",
                    "date": str(date.today()),
                }
                st.session_state.registration_requests.append(req)
                email_sent = send_registration_email(req)
                wa_sent = send_whatsapp_notification(req)
                if email_sent or wa_sent:
                    st.success("Request submitted! You have been notified by email and/or WhatsApp.")
                else:
                    st.success("Request submitted! The host can see it in the Super Admin panel.")
                st.rerun()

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
    tab_schools, tab_admins, tab_requests = st.tabs(["Schools", "School Admins", "Registration Requests"])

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

    with tab_requests:
        st.subheader("School Registration Requests")
        requests = ss.registration_requests
        if not requests:
            st.info("No registration requests yet.")
        else:
            pending = [r for r in requests if r["status"] == "Pending"]
            if pending:
                st.markdown(f"**{len(pending)} pending request(s)**")
                for req in pending:
                    with st.expander(f"{req['school_name']} ({req['level']}) — {req['contact_name']}"):
                        st.write(f"**Email:** {req['contact_email']}")
                        st.write(f"**Phone:** {req.get('phone') or 'N/A'}")
                        st.write(f"**Message:** {req.get('message') or 'N/A'}")
                        st.write(f"**Submitted:** {req['date']}")
                        col1, col2 = st.columns(2)
                        if col1.button("Approve & Create School", key=f"approve_{req['id']}"):
                            # Create the school
                            sid = new_id("sch")
                            code = req["school_name"][:3].upper() + str(uuid.uuid4())[:3].upper()
                            new_school = pd.DataFrame([{
                                "id": sid, "name": req["school_name"], "level": req["level"],
                                "code": code, "active": True
                            }])
                            ss.schools = pd.concat([ss.schools, new_school], ignore_index=True)
                            ss.school_data[sid] = new_store()
                            req["status"] = "Approved"
                            flash(f"School '{req['school_name']}' approved and created. Code: {code}")
                            st.rerun()
                        if col2.button("Reject", key=f"reject_{req['id']}"):
                            req["status"] = "Rejected"
                            flash(f"Request from {req['school_name']} rejected.")
                            st.rerun()
            else:
                st.success("No pending requests.")

            # Show history
            with st.expander("Request History"):
                hist = pd.DataFrame(requests)
                if not hist.empty:
                    st.dataframe(hist[["school_name", "level", "contact_name", "contact_email", "status", "date"]],
                                 width="stretch", hide_index=True)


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
                cname = st.text_input("Class Name").strip()
                csub = st.selectbox("Subject", subjects, key="csub")
                topts = ["None"] + data["teachers"]["name"].tolist() if not data["teachers"].empty else ["None"]
                tsel = st.selectbox("Teacher", topts)
                if st.form_submit_button("Add Class") and cname:
                    tid = None
                    if tsel != "None" and not data["teachers"].empty:
                        tid = data["teachers"][data["teachers"]["name"] == tsel]["id"].iloc[0]
                    add_row(data, "classes", {"id": new_id("c"), "name": cname, "subject": csub, "teacher_id": tid})
                    flash("Class added.")
                    st.rerun()
        show_table(data["classes"], data, "No classes yet.")


def render_timetable(data: dict, classes: pd.DataFrame) -> None:
    st.header("Timetable")
    if role in ["SchoolAdmin", "Teacher"] and not classes.empty:
        with st.form("add_tt", clear_on_submit=True):
            class_id = pick("Class", classes, "tt_class")
            day = st.selectbox("Day", DAYS)
            c1, c2 = st.columns(2)
            start = c1.text_input("Start Time (HH:MM)", "08:00")
            end = c2.text_input("End Time (HH:MM)", "09:00")
            room = st.text_input("Room")
            if st.form_submit_button("Add to Timetable"):
                # Simple overlap check
                existing = data["timetable"][(data["timetable"]["class_id"] == class_id) & (data["timetable"]["day"] == day)]
                conflict = False
                for _, row in existing.iterrows():
                    if overlaps(start, end, row["start_time"], row["end_time"]):
                        conflict = True
                        break
                if conflict:
                    st.error("Time slot overlaps with an existing entry.")
                else:
                    add_row(data, "timetable", {"id": new_id("tt"), "class_id": class_id, "day": day, "start_time": start, "end_time": end, "room": room})
                    flash("Timetable entry added.")
                    st.rerun()

    tt = only_mine(data["timetable"], classes)
    show_table(tt, data, "No timetable entries yet.")


def render_materials(data: dict, classes: pd.DataFrame) -> None:
    st.header("Online Learning Materials")
    if role in ["SchoolAdmin", "Teacher"] and not classes.empty:
        with st.form("add_mat", clear_on_submit=True):
            class_id = pick("Class", classes, "mat_class")
            title = st.text_input("Title").strip()
            mtype = st.selectbox("Type", ["PDF", "Video", "Link", "Document", "Quiz"])
            link = st.text_input("Link / URL").strip()
            if st.form_submit_button("Add Material") and title and link:
                add_row(data, "materials", {"id": new_id("m"), "class_id": class_id, "title": title, "type": mtype, "link": link, "uploaded": str(date.today())})
                flash("Material added.")
                st.rerun()

    mats = only_mine(data["materials"], classes)
    show_table(mats, data, "No materials yet.")


def render_attendance(data: dict, classes: pd.DataFrame) -> None:
    st.header("Attendance")
    if role in ["SchoolAdmin", "Teacher"] and not data["students"].empty and not classes.empty:
        with st.form("att", clear_on_submit=True):
            student_id = pick("Student", data["students"], "att_student")
            class_id = pick("Class", classes, "att_class")
            adate = st.date_input("Date", date.today())
            status = st.selectbox("Status", STATUSES)
            if st.form_submit_button("Record"):
                add_row(data, "attendance", {"id": new_id("a"), "student_id": student_id, "class_id": class_id, "date": str(adate), "status": status})
                flash("Attendance recorded.")
                st.rerun()

    att = only_mine(data["attendance"], classes)
    show_table(att, data, "No attendance records yet.")


def render_grades(data: dict, classes: pd.DataFrame) -> None:
    st.header("Grades")
    if role in ["SchoolAdmin", "Teacher"] and not data["students"].empty and not classes.empty:
        with st.form("grade", clear_on_submit=True):
            student_id = pick("Student", data["students"], "gr_student")
            class_id = pick("Class", classes, "gr_class")
            score = st.number_input("Score", 0.0, 100.0, 75.0)
            term = st.selectbox("Term", TERMS)
            if st.form_submit_button("Save Grade"):
                add_row(data, "grades", {"id": new_id("g"), "student_id": student_id, "class_id": class_id, "score": score, "term": term})
                flash("Grade saved.")
                st.rerun()

    grd = only_mine(data["grades"], classes)
    show_table(grd, data, "No grades yet.")
    if not grd.empty:
        st.metric("Average Score", f"{grd['score'].astype(float).mean():.1f}")


# ---------------------------------------------------------------------------
# KNEC SBA (School-Based Assessment)
# ---------------------------------------------------------------------------
def class_label(r) -> str:
    return f"{r['name']} ({r['subject']})"


def delete_tasks(data: dict, task_ids: list) -> None:
    data["tasks"] = data["tasks"][~data["tasks"]["id"].isin(task_ids)].reset_index(drop=True)
    data["task_scores"] = data["task_scores"][~data["task_scores"]["task_id"].isin(task_ids)].reset_index(drop=True)
    # Also clean evidence files if desired (optional)
    for tid in task_ids:
        ev = data["evidence"][data["evidence"]["task_id"] == tid]
        for _, r in ev.iterrows():
            Path(r["path"]).unlink(missing_ok=True)
    data["evidence"] = data["evidence"][~data["evidence"]["task_id"].isin(task_ids)].reset_index(drop=True)


def render_sba_tasks(data: dict, classes: pd.DataFrame) -> None:
    st.subheader("Create project tasks")
    if classes.empty:
        st.info("Add a class first.")
        return
    with st.form("create_tasks", clear_on_submit=True):
        c1, c2 = st.columns(2)
        class_id = c1.selectbox("Class", classes["id"].tolist(), format_func=lambda i: class_label(classes[classes["id"] == i].iloc[0]), key="task_class")
        term = c2.selectbox("Term", TERMS, key="task_term")
        base = st.text_input("Project title", placeholder="e.g. Science Project").strip()
        c3, c4 = st.columns(2)
        count = c3.number_input("How many tasks?", 1, 30, 3)
        max_marks = c4.number_input("Marks per task", 1, 100, 20)
        desc = st.text_area("Instructions (optional)")
        if st.form_submit_button("Create tasks"):
            if not base:
                st.error("Give the project a title.")
            else:
                tasks = data["tasks"]
                start = len(tasks[(tasks["class_id"] == class_id) & (tasks["term"] == term)]) + 1
                for i in range(int(count)):
                    add_row(data, "tasks", {"id": new_id("tk"), "class_id": class_id, "title": f"{base} – Task {start + i}",
                                            "description": desc, "max_marks": float(max_marks), "term": term})
                flash(f"Created {int(count)} task(s).")
                st.rerun()

    st.subheader("Manage tasks")
    class_id = pick("Show tasks for", classes, "manage_class", class_label)
    view = data["tasks"][data["tasks"]["class_id"] == class_id].set_index("id")
    if view.empty:
        st.caption("No tasks for this class yet.")
        return
    with st.form("edit_tasks"):
        edited = st.data_editor(
            view, width="stretch", disabled=["term"], column_order=["title", "term", "max_marks", "description"],
            column_config={"max_marks": st.column_config.NumberColumn("Max marks", min_value=1.0, max_value=100.0)},
            key=f"tasks_{class_id}",
        )
        if st.form_submit_button("Save changes"):
            for tid, r in edited.iterrows():
                data["tasks"].loc[data["tasks"]["id"] == tid, ["title", "max_marks", "description"]] = [r["title"], r["max_marks"], r["description"]]
            flash("Tasks updated.")
            st.rerun()

    with st.expander("Delete tasks"):
        labels = {i: f"{r['title']} · {r['term']}" for i, r in view.iterrows()}
        doomed = st.multiselect("Tasks to delete", list(labels), format_func=labels.get)
        sure = st.checkbox("I understand this also deletes their scores and uploaded photos/videos")
        if st.button("Delete selected") and doomed and sure:
            delete_tasks(data, doomed)
            flash(f"Deleted {len(doomed)} task(s).")
            st.rerun()


def render_sba_scoring(data: dict, classes: pd.DataFrame) -> None:
    class_id = pick("Class / subject", classes, "sc_class", class_label)
    tasks = data["tasks"][data["tasks"]["class_id"] == class_id]
    if tasks.empty:
        st.info("Create tasks for this class first.")
        return
    task_id = pick("Task", tasks, "sc_task", lambda r: f"{r['title']} · {r['term']} (out of {r['max_marks']:g})")
    max_marks = float(tasks.loc[tasks["id"] == task_id, "max_marks"].iloc[0])

    existing = data["task_scores"][data["task_scores"]["task_id"] == task_id]
    prior = dict(zip(existing["student_id"], existing["score"].astype(float)))
    remarks = dict(zip(existing["student_id"], existing["remarks"]))
    students = data["students"]
    editor_df = pd.DataFrame({
        "student_id": students["id"].values,
        "Learner": students["name"].values,
        "Grade": students["grade"].values,
        "Score": [prior.get(i, float("nan")) for i in students["id"]],
        "Remarks": [remarks.get(i, "") for i in students["id"]],
    })
    with st.form("score_form"):
        edited = st.data_editor(
            editor_df, hide_index=True, width="stretch", disabled=["Learner", "Grade"],
            column_order=["Learner", "Grade", "Score", "Remarks"],
            column_config={"Score": st.column_config.NumberColumn(f"Score (/{max_marks:g})", min_value=0.0, max_value=max_marks, step=0.5)},
            key=f"sc_{task_id}",
        )
        if st.form_submit_button("Save scores"):
            saved = 0
            for _, r in edited.iterrows():
                if pd.notna(r["Score"]):
                    upsert(data, "task_scores", ["task_id", "student_id"],
                           {"task_id": task_id, "student_id": r["student_id"], "score": float(r["Score"]), "remarks": r["Remarks"] or ""})
                    saved += 1
            flash(f"Saved {saved} score(s).")
            st.rerun()

    scored = existing.assign(score=existing["score"].astype(float))
    if not scored.empty:
        scored["percent"] = (scored["score"] / max_marks * 100).round(1)
        scored["level"] = scored["percent"].map(lambda p: performance_level(p)[0])
        show_table(scored[["student_id", "score", "percent", "level", "remarks"]], data)


def render_sba_evidence(data: dict, classes: pd.DataFrame, school_id: str) -> None:
    class_id = pick("Class / subject", classes, "ev_class", class_label)
    tasks = data["tasks"][data["tasks"]["class_id"] == class_id]
    if tasks.empty:
        st.info("Create tasks for this class first.")
        return
    task_id = pick("Task", tasks, "ev_task", lambda r: f"{r['title']} · {r['term']}")
    snames = dict(zip(data["students"]["id"], data["students"]["name"]))
    student_id = st.selectbox("Learner", [None] + list(snames),
                              format_func=lambda i: "Whole class / group" if i is None else snames[i], key="ev_student")

    with st.form("evidence_form", clear_on_submit=True):
        files = st.file_uploader("Photos and videos", type=IMAGE_EXT + VIDEO_EXT, accept_multiple_files=True)
        caption = st.text_input("Caption (optional)").strip()
        if st.form_submit_button("Upload"):
            too_big = [f.name for f in files if f.size > MAX_UPLOAD_MB * 1024 * 1024]
            if not files:
                st.error("Choose at least one file.")
            elif too_big:
                st.error(f"Too large (max {MAX_UPLOAD_MB} MB): {', '.join(too_big)}")
            else:
                folder = UPLOAD_DIR / school_id / task_id
                folder.mkdir(parents=True, exist_ok=True)
                for f in files:
                    path = folder / f"{uuid.uuid4().hex[:8]}_{safe_name(f.name)}"
                    path.write_bytes(f.getbuffer())
                    kind = "Photo" if f.name.rsplit(".", 1)[-1].lower() in IMAGE_EXT else "Video"
                    add_row(data, "evidence", {"id": new_id("ev"), "task_id": task_id, "student_id": student_id, "kind": kind,
                                               "filename": f.name, "path": str(path), "caption": caption, "uploaded": str(date.today())})
                flash(f"Uploaded {len(files)} file(s).")
                st.rerun()

    st.subheader("Gallery")
    gallery = data["evidence"][data["evidence"]["task_id"] == task_id]
    if student_id:
        gallery = gallery[gallery["student_id"] == student_id]
    if gallery.empty:
        st.caption("No photos or videos uploaded for this selection yet.")
        return
    cols = st.columns(3)
    for n, (_, r) in enumerate(gallery.iterrows()):
        with cols[n % 3]:
            path = Path(r["path"])
            if not path.exists():
                st.warning(f"Missing file: {r['filename']}")
            elif r["kind"] == "Photo":
                st.image(str(path), width="stretch")
            else:
                st.video(str(path))
            who = snames.get(r["student_id"], "Whole class / group")
            st.caption(f"**{who}** · {r['uploaded']}" + (f"  \n{r['caption']}" if r["caption"] else ""))
            if st.button("Delete", key=f"del_{r['id']}"):
                path.unlink(missing_ok=True)
                data["evidence"] = data["evidence"][data["evidence"]["id"] != r["id"]].reset_index(drop=True)
                st.rerun()


def render_sba(data: dict, classes: pd.DataFrame, school_id: str) -> None:
    st.header("KNEC Projects (School-Based Assessment)")
    if classes.empty:
        st.info("No classes available." if role == "Teacher" else "Add a class first.")
        return
    t_tasks, t_scores, t_evidence = st.tabs(["Tasks", "Scoring", "Photos & Videos"])
    with t_tasks:
        render_sba_tasks(data, classes)
    with t_scores:
        render_sba_scoring(data, classes)
    with t_evidence:
        render_sba_evidence(data, classes, school_id)


# ---------------------------------------------------------------------------
# Report forms
# ---------------------------------------------------------------------------
def auto_remark(code: str | None) -> str:
    if code is None:
        return "No assessment data has been recorded for this term."
    return {
        "EE": "Outstanding performance this term. Keep up the excellent work and continue to challenge yourself.",
        "ME": "Good progress this term. Keep practising to move even higher.",
        "AE": "Making progress but needs more practice and support in several learning areas.",
        "BE": "Needs significant support. Please work closely with the class teacher and practise regularly at home.",
    }[code[:2]]


def compile_report(data: dict, student, term: str, classes: pd.DataFrame, sba_weight: float) -> dict:
    sid, w = student["id"], sba_weight / 100
    rows, task_rows = [], []
    for _, c in classes.iterrows():
        g = data["grades"][(data["grades"]["student_id"] == sid) & (data["grades"]["class_id"] == c["id"]) & (data["grades"]["term"] == term)]
        exam = float(g["score"].iloc[-1]) if not g.empty else None
        ctasks = data["tasks"][(data["tasks"]["class_id"] == c["id"]) & (data["tasks"]["term"] == term)]
        got = out_of = done = 0.0
        for _, t in ctasks.iterrows():
            s = data["task_scores"][(data["task_scores"]["task_id"] == t["id"]) & (data["task_scores"]["student_id"] == sid)]
            if s.empty:
                continue
            got += float(s["score"].iloc[0]); out_of += float(t["max_marks"]); done += 1
            task_rows.append({"area": c["subject"], "task": t["title"], "score": float(s["score"].iloc[0]),
                              "out_of": float(t["max_marks"]), "remarks": s["remarks"].iloc[0] or ""})
        sba = got / out_of * 100 if out_of else None
        if exam is None and sba is None:
            continue
        overall = exam * (1 - w) + sba * w if exam is not None and sba is not None else (exam if exam is not None else sba)
        code, points, descriptor = performance_level(overall)
        rows.append({"area": c["subject"], "exam": exam, "tasks": f"{int(done)}/{len(ctasks)}", "sba": sba,
                     "overall": overall, "level": code, "points": points, "descriptor": descriptor})

    att = only_mine(data["attendance"], classes)
    att = att[att["student_id"] == sid]
    counts = {s: int((att["status"] == s).sum()) for s in STATUSES}
    avg = sum(r["overall"] for r in rows) / len(rows) if rows else None
    return {
        "student": student["name"], "grade": student["grade"], "rows": rows, "tasks": task_rows,
        "attendance": counts, "attendance_rate": (1 - counts["Absent"] / len(att)) * 100 if len(att) else None,
        "avg": avg, "total_points": sum(r["points"] for r in rows),
        "teacher_comment": auto_remark(performance_level(avg)[0] if avg is not None else None), "head_comment": "",
    }


def build_pdf(school_name: str, reports: list[dict], term: str, year: int, sba_weight: float) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    base = getSampleStyleSheet()
    title = ParagraphStyle("t", parent=base["Title"], textColor=colors.HexColor("#1e3a5f"), fontSize=18, spaceAfter=2)
    sub = ParagraphStyle("s", parent=base["Normal"], alignment=1, fontSize=11, textColor=colors.HexColor("#475569"))
    h = ParagraphStyle("h", parent=base["Heading3"], textColor=colors.HexColor("#1e3a5f"), spaceBefore=10, spaceAfter=4)
    cell = ParagraphStyle("c", parent=base["Normal"], fontSize=9, leading=11)
    small = ParagraphStyle("sm", parent=base["Normal"], fontSize=8, textColor=colors.HexColor("#64748b"))

    def table(data, widths, header=True):
        t = Table(data, colWidths=[w * mm for w in widths], repeatRows=1 if header else 0)
        style = [("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cbd5e1")), ("FONTSIZE", (0, 0), (-1, -1), 9),
                 ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")])]
        if header:
            style += [("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1e3a5f")), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                      ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold")]
        t.setStyle(TableStyle(style))
        return t

    pct = lambda v: "—" if v is None else f"{v:.1f}"
    P = lambda text: Paragraph(escape(str(text)), cell)

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=15 * mm, bottomMargin=15 * mm,
                            title=f"Report forms – {term} {year}")
    story = []
    for n, rep in enumerate(reports):
        story += [Paragraph(escape(school_name), title), Paragraph(f"Learner Progress Report · {term} {year}", sub), Spacer(1, 8)]
        story.append(table([[P("Learner"), P(rep["student"]), P("Grade"), P(rep["grade"])]], [30, 80, 25, 40], header=False))
        story.append(Paragraph("Learning area performance", h))
        main = [["Learning area", "Exam %", "SBA tasks", "SBA %", "Overall %", "Level", "Points"]]
        main += [[P(r["area"]), pct(r["exam"]), r["tasks"], pct(r["sba"]), pct(r["overall"]), r["level"], r["points"]] for r in rep["rows"]]
        if not rep["rows"]:
            main.append([P("No assessment data recorded"), "", "", "", "", "", ""])
        else:
            main.append([P("Total / average"), "", "", "", pct(rep["avg"]), performance_level(rep["avg"])[0], rep["total_points"]])
        story.append(table(main, [55, 18, 22, 18, 22, 20, 20]))
        story.append(Paragraph(f"Overall % = exam {100 - sba_weight:g}% + SBA {sba_weight:g}% where both are available. "
                               "Levels follow the KNEC 8-level scale (EE1 = 8 points … BE2 = 1 point).", small))
        if rep["tasks"]:
            story.append(Paragraph("KNEC project / SBA tasks", h))
            tk = [["Learning area", "Task", "Marks", "Out of", "Remarks"]]
            tk += [[P(t["area"]), P(t["task"]), f"{t['score']:g}", f"{t['out_of']:g}", P(t["remarks"])] for t in rep["tasks"]]
            story.append(table(tk, [35, 62, 18, 18, 42]))
        a = rep["attendance"]
        story.append(Paragraph("Attendance", h))
        story.append(table([["Present", "Late", "Absent", "Attendance rate"],
                            [a["Present"], a["Late"], a["Absent"], "—" if rep["attendance_rate"] is None else f"{rep['attendance_rate']:.0f}%"]],
                           [40, 40, 40, 55]))
        story.append(Paragraph("Comments", h))
        story.append(table([[P("Class teacher"), P(rep["teacher_comment"])], [P("Head teacher"), P(rep["head_comment"])]], [35, 140], header=False))
        story.append(Spacer(1, 24))
        story.append(table([["Class teacher signature:", "", "Head teacher signature:", "", "Date:", ""]], [38, 30, 38, 30, 12, 27], header=False))
        if n < len(reports) - 1:
            story.append(PageBreak())
    doc.build(story)
    return buf.getvalue()


def render_reports(data: dict, classes: pd.DataFrame, school_name: str) -> None:
    st.header("Report Forms")
    students = data["students"]
    if students.empty:
        st.info("Add learners first.")
        return
    if classes.empty:
        st.info("No classes available." if role == "Teacher" else "Add a class first.")
        return

    c1, c2, c3, c4 = st.columns(4)
    term = c1.selectbox("Term", TERMS, key="rep_term")
    year = int(c2.number_input("Year", 2020, 2100, date.today().year, key="rep_year"))
    weight = c3.slider("SBA weight in overall (%)", 0, 100, 30, 5, key="rep_weight")
    scope = c4.radio("Generate for", ["One learner", "Whole grade"], key="rep_scope")

    if scope == "One learner":
        sid = pick("Learner", students, "rep_student", lambda r: f"{r['name']} ({r['grade']})")
        rep = compile_report(data, students[students["id"] == sid].iloc[0], term, classes, weight)
        rep["teacher_comment"] = st.text_area("Class teacher's comment", rep["teacher_comment"], key=f"rep_tc_{sid}_{term}")
        rep["head_comment"] = st.text_area("Head teacher's comment", key=f"rep_hc_{sid}_{term}")
        reports, fname = [rep], f"report_{safe_name(rep['student'])}_{term.replace(' ', '')}.pdf"
        m1, m2 = st.columns(2)
        m1.metric("Average", "—" if rep["avg"] is None else f"{rep['avg']:.1f}% ({performance_level(rep['avg'])[0]})")
        m2.metric("Total points", rep["total_points"])
        if rep["rows"]:
            st.dataframe(pd.DataFrame(rep["rows"]).rename(columns={"area": "Learning area", "exam": "Exam %", "tasks": "SBA tasks", "sba": "SBA %",
                                                                    "overall": "Overall %", "level": "Level", "points": "Points", "descriptor": "Descriptor"}).round(1),
                         width="stretch", hide_index=True)
        else:
            st.warning("No exam grades or SBA task scores recorded for this learner and term yet.")
    else:
        grade = st.selectbox("Grade", sorted(students["grade"].unique()), key="rep_grade")
        cohort = students[students["grade"] == grade]
        reports = [compile_report(data, s, term, classes, weight) for _, s in cohort.iterrows()]
        fname = f"reports_{safe_name(grade)}_{term.replace(' ', '')}.pdf"
        st.dataframe(pd.DataFrame([{"Learner": r["student"], "Average %": None if r["avg"] is None else round(r["avg"], 1),
                                    "Level": performance_level(r["avg"])[0] if r["avg"] is not None else "—",
                                    "Total points": r["total_points"]} for r in reports]), width="stretch", hide_index=True)
        st.caption("Comments are auto-generated for whole-grade reports; generate a single learner's form to write personal comments.")

    try:
        pdf = build_pdf(school_name, reports, term, year, weight)
    except ImportError:
        st.warning("PDF export needs the `reportlab` package: run `pip install reportlab`.")
        return
    st.download_button(f"Download PDF ({len(reports)} report form{'s' if len(reports) != 1 else ''})", pdf, fname, "application/pdf")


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

    tabs = st.tabs(["Dashboard", "Students", "Teachers & Classes", "Timetable", "Materials", "Attendance", "Grades",
                    "KNEC Projects", "Report Forms"])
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
    with tabs[7]:
        render_sba(data, classes, school_id)
    with tabs[8]:
        render_reports(data, classes, info["name"])


if role == "SuperAdmin":
    render_superadmin()
else:
    render_school()
