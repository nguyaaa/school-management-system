import streamlit as st
import pandas as pd
from datetime import date, datetime
import uuid

# ---------------------------------------------------------------------------
# Data initialization (multi-school)
# ---------------------------------------------------------------------------
def init_data():
    if "schools" not in st.session_state:
        st.session_state.schools = pd.DataFrame([
            {"id": "sch001", "name": "Green Valley Primary", "level": "Primary", "code": "GVP", "active": True},
            {"id": "sch002", "name": "Sunrise JSS", "level": "JSS", "code": "SJS", "active": True},
            {"id": "sch003", "name": "Hilltop Senior School", "level": "Senior", "code": "HSS", "active": True},
        ])

    if "users" not in st.session_state:
        st.session_state.users = {
            "superadmin": {"password": "super123", "role": "SuperAdmin", "school_id": None},
            "admin_primary": {"password": "admin123", "role": "SchoolAdmin", "school_id": "sch001"},
            "admin_jss": {"password": "admin123", "role": "SchoolAdmin", "school_id": "sch002"},
            "admin_senior": {"password": "admin123", "role": "SchoolAdmin", "school_id": "sch003"},
            "teacher1": {"password": "teach123", "role": "Teacher", "school_id": "sch001"},
        }

    # Per-school data stores
    if "school_data" not in st.session_state:
        st.session_state.school_data = {}

    # Sample data for each school
    sample = {
        "sch001": {  # Primary
            "students": pd.DataFrame([
                {"id": "s001", "name": "Emma Brown", "grade": "Grade 3", "email": "emma@gvp.edu"},
                {"id": "s002", "name": "Liam Davis", "grade": "Grade 5", "email": "liam@gvp.edu"},
            ]),
            "teachers": pd.DataFrame([
                {"id": "t001", "name": "Ms. Grace", "subject": "English", "email": "grace@gvp.edu"},
            ]),
            "classes": pd.DataFrame([
                {"id": "c001", "name": "English 3A", "subject": "English", "teacher_id": "t001"},
            ]),
        },
        "sch002": {  # JSS
            "students": pd.DataFrame([
                {"id": "s003", "name": "Noah Wilson", "grade": "JSS 2", "email": "noah@sjs.edu"},
            ]),
            "teachers": pd.DataFrame([
                {"id": "t002", "name": "Mr. Paul", "subject": "Mathematics", "email": "paul@sjs.edu"},
            ]),
            "classes": pd.DataFrame([
                {"id": "c002", "name": "Math JSS2", "subject": "Mathematics", "teacher_id": "t002"},
            ]),
        },
        "sch003": {  # Senior
            "students": pd.DataFrame([
                {"id": "s004", "name": "Olivia Taylor", "grade": "SS 2", "email": "olivia@hss.edu"},
            ]),
            "teachers": pd.DataFrame([
                {"id": "t003", "name": "Dr. Helen", "subject": "Physics", "email": "helen@hss.edu"},
            ]),
            "classes": pd.DataFrame([
                {"id": "c003", "name": "Physics SS2", "subject": "Physics", "teacher_id": "t003"},
            ]),
        },
    }
    for sid, data in sample.items():
        if sid not in st.session_state.school_data:
            st.session_state.school_data[sid] = {
                "students": data["students"],
                "teachers": data["teachers"],
                "classes": data["classes"],
                "attendance": pd.DataFrame(columns=["id", "student_id", "class_id", "date", "status"]),
                "grades": pd.DataFrame(columns=["id", "student_id", "class_id", "score", "term"]),
                "timetable": pd.DataFrame(columns=["id", "class_id", "day", "start_time", "end_time", "room"]),
                "materials": pd.DataFrame(columns=["id", "class_id", "title", "type", "link", "uploaded"]),
            }

# Subjects by level
SUBJECTS = {
    "Primary": ["English", "Mathematics", "Science", "Social Studies", "Creative Arts", "Physical Education", "Religious Education"],
    "JSS": ["English", "Mathematics", "Basic Science", "Basic Technology", "Social Studies", "Business Studies", "Civic Education", "French", "Computer Studies", "Physical Education"],
    "Senior": ["English", "Mathematics", "Physics", "Chemistry", "Biology", "Economics", "Government", "Literature", "Geography", "Computer Science", "Further Mathematics", "Agricultural Science"],
}

init_data()

# ---------------------------------------------------------------------------
# UI Theme
# ---------------------------------------------------------------------------
st.markdown("""
<style>
    .main { background-color: #f8fafc; }
    h1, h2, h3 { color: #1e3a5f; }
    .stMetric { background: white; padding: 15px; border-radius: 10px; box-shadow: 0 1px 4px rgba(0,0,0,0.08); }
    .stButton>button { background-color: #2563eb; color: white; border-radius: 8px; }
    .stButton>button:hover { background-color: #1d4ed8; }
</style>
""", unsafe_allow_html=True)

st.set_page_config(page_title="School Management System", layout="wide", page_icon="🏫")

# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------
if "logged_in" not in st.session_state:
    st.session_state.logged_in = False
    st.session_state.user = None

if not st.session_state.logged_in:
    st.title("🏫 Multi-School Management System")
    st.markdown("### Host / School Login")
    col1, col2, col3 = st.columns([1, 2, 1])
    with col2:
        with st.form("login"):
            username = st.text_input("Username")
            password = st.text_input("Password", type="password")
            if st.form_submit_button("Login", use_container_width=True):
                user = st.session_state.users.get(username)
                if user and user["password"] == password:
                    st.session_state.logged_in = True
                    st.session_state.user = {"username": username, **user}
                    st.rerun()
                else:
                    st.error("Invalid credentials")
        st.info("""
        **Demo Accounts**  
        Super Admin (Host): `superadmin` / `super123`  
        Primary School Admin: `admin_primary` / `admin123`  
        JSS Admin: `admin_jss` / `admin123`  
        Senior Admin: `admin_senior` / `admin123`
        """)
    st.stop()

# ---------------------------------------------------------------------------
# Logged-in experience
# ---------------------------------------------------------------------------
user = st.session_state.user
role = user["role"]
school_id = user.get("school_id")

with st.sidebar:
    st.markdown(f"### {user['username']}")
    st.caption(f"Role: **{role}**")
    if school_id:
        school_name = st.session_state.schools[st.session_state.schools["id"] == school_id]["name"].iloc[0]
        st.caption(f"School: **{school_name}**")
    if st.button("Logout", use_container_width=True):
        st.session_state.logged_in = False
        st.session_state.user = None
        st.rerun()

st.title("🏫 School Management System")

# ====================== SUPER ADMIN ======================
if role == "SuperAdmin":
    st.header("Host Control Panel — Register & Manage Schools")
    tab1, tab2 = st.tabs(["Schools", "Create School Admin"])

    with tab1:
        st.subheader("Registered Schools")
        st.dataframe(st.session_state.schools, use_container_width=True, hide_index=True)

        st.markdown("---")
        st.subheader("Register New School")
        with st.form("new_school"):
            name = st.text_input("School Name")
            level = st.selectbox("Level", ["Primary", "JSS", "Senior"])
            code = st.text_input("School Code (short)")
            if st.form_submit_button("Register School") and name and code:
                new_id = "sch" + str(uuid.uuid4())[:6]
                new_row = pd.DataFrame([{
                    "id": new_id, "name": name, "level": level, "code": code, "active": True
                }])
                st.session_state.schools = pd.concat([st.session_state.schools, new_row], ignore_index=True)
                # Initialize empty data for the new school
                st.session_state.school_data[new_id] = {
                    "students": pd.DataFrame(columns=["id", "name", "grade", "email"]),
                    "teachers": pd.DataFrame(columns=["id", "name", "subject", "email"]),
                    "classes": pd.DataFrame(columns=["id", "name", "subject", "teacher_id"]),
                    "attendance": pd.DataFrame(columns=["id", "student_id", "class_id", "date", "status"]),
                    "grades": pd.DataFrame(columns=["id", "student_id", "class_id", "score", "term"]),
                    "timetable": pd.DataFrame(columns=["id", "class_id", "day", "start_time", "end_time", "room"]),
                    "materials": pd.DataFrame(columns=["id", "class_id", "title", "type", "link", "uploaded"]),
                }
                st.success(f"School '{name}' registered!")
                st.rerun()

    with tab2:
        st.subheader("Create School Admin Account")
        with st.form("new_admin"):
            uname = st.text_input("Username")
            pwd = st.text_input("Password")
            school_opts = st.session_state.schools["name"].tolist()
            selected_school = st.selectbox("Assign to School", school_opts)
            if st.form_submit_button("Create Admin") and uname and pwd:
                sid = st.session_state.schools[st.session_state.schools["name"] == selected_school]["id"].iloc[0]
                st.session_state.users[uname] = {
                    "password": pwd, "role": "SchoolAdmin", "school_id": sid
                }
                st.success(f"Admin '{uname}' created for {selected_school}")
                st.rerun()

        st.markdown("**Existing Users**")
        users_df = pd.DataFrame([
            {"username": k, "role": v["role"], "school_id": v.get("school_id", "-")}
            for k, v in st.session_state.users.items()
        ])
        st.dataframe(users_df, use_container_width=True, hide_index=True)

# ====================== SCHOOL ADMIN / TEACHER ======================
else:
    if not school_id or school_id not in st.session_state.school_data:
        st.error("No school assigned to this account.")
        st.stop()

    data = st.session_state.school_data[school_id]
    school_info = st.session_state.schools[st.session_state.schools["id"] == school_id].iloc[0]
    level = school_info["level"]
    subjects = SUBJECTS.get(level, [])

    st.caption(f"**{school_info['name']}** · Level: {level}")

    tabs = st.tabs(["Dashboard", "Students", "Teachers & Classes", "Timetable", "Materials", "Attendance", "Grades"])

    # Dashboard
    with tabs[0]:
        st.header("Dashboard")
        c1, c2, c3 = st.columns(3)
        c1.metric("Students", len(data["students"]))
        c2.metric("Teachers", len(data["teachers"]))
        c3.metric("Classes", len(data["classes"]))

    # Students
    with tabs[1]:
        st.header("Students")
        can_edit = role in ["SchoolAdmin", "Teacher"]
        if can_edit:
            with st.form("add_student"):
                name = st.text_input("Name")
                grade = st.text_input("Grade / Class")
                email = st.text_input("Email")
                if st.form_submit_button("Add Student") and name:
                    new = pd.DataFrame([{"id": str(uuid.uuid4())[:8], "name": name, "grade": grade, "email": email}])
                    data["students"] = pd.concat([data["students"], new], ignore_index=True)
                    st.success("Added")
                    st.rerun()
        if not data["students"].empty:
            st.dataframe(data["students"], use_container_width=True, hide_index=True)

    # Teachers & Classes
    with tabs[2]:
        st.header("Teachers & Classes")
        col1, col2 = st.columns(2)
        with col1:
            st.subheader("Teachers")
            if role == "SchoolAdmin":
                with st.form("add_teacher"):
                    tname = st.text_input("Teacher Name")
                    tsub = st.selectbox("Subject", subjects)
                    temail = st.text_input("Email")
                    if st.form_submit_button("Add Teacher") and tname:
                        new = pd.DataFrame([{"id": str(uuid.uuid4())[:8], "name": tname, "subject": tsub, "email": temail}])
                        data["teachers"] = pd.concat([data["teachers"], new], ignore_index=True)
                        st.success("Added")
                        st.rerun()
            if not data["teachers"].empty:
                st.dataframe(data["teachers"], use_container_width=True, hide_index=True)
        with col2:
            st.subheader("Classes")
            if role == "SchoolAdmin":
                with st.form("add_class"):
                    cname = st.text_input("Class Name")
                    csub = st.selectbox("Subject", subjects, key="csub")
                    topts = ["None"] + data["teachers"]["name"].tolist() if not data["teachers"].empty else ["None"]
                    tsel = st.selectbox("Teacher", topts)
                    if st.form_submit_button("Add Class") and cname:
                        tid = None
                        if tsel != "None" and not data["teachers"].empty:
                            tid = data["teachers"][data["teachers"]["name"] == tsel]["id"].iloc[0]
                        new = pd.DataFrame([{"id": str(uuid.uuid4())[:8], "name": cname, "subject": csub, "teacher_id": tid}])
                        data["classes"] = pd.concat([data["classes"], new], ignore_index=True)
                        st.success("Added")
                        st.rerun()
            if not data["classes"].empty:
                st.dataframe(data["classes"], use_container_width=True, hide_index=True)

    # Timetable
    with tabs[3]:
        st.header("Timetable")
        if role in ["SchoolAdmin", "Teacher"] and not data["classes"].empty:
            with st.form("add_tt"):
                cname = st.selectbox("Class", data["classes"]["name"].tolist())
                day = st.selectbox("Day", ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"])
                start = st.text_input("Start", "08:00")
                end = st.text_input("End", "09:00")
                room = st.text_input("Room")
                if st.form_submit_button("Add Slot"):
                    cid = data["classes"][data["classes"]["name"] == cname]["id"].iloc[0]
                    new = pd.DataFrame([{"id": str(uuid.uuid4())[:8], "class_id": cid, "day": day, "start_time": start, "end_time": end, "room": room}])
                    data["timetable"] = pd.concat([data["timetable"], new], ignore_index=True)
                    st.success("Added")
                    st.rerun()
        if not data["timetable"].empty:
            st.dataframe(data["timetable"], use_container_width=True, hide_index=True)

    # Materials
    with tabs[4]:
        st.header("Online Learning Materials")
        if role in ["SchoolAdmin", "Teacher"] and not data["classes"].empty:
            with st.form("add_mat"):
                cname = st.selectbox("Class", data["classes"]["name"].tolist(), key="matc")
                title = st.text_input("Title")
                mtype = st.selectbox("Type", ["PDF", "Video", "Link", "Document"])
                link = st.text_input("Link")
                if st.form_submit_button("Add Material") and title:
                    cid = data["classes"][data["classes"]["name"] == cname]["id"].iloc[0]
                    new = pd.DataFrame([{"id": str(uuid.uuid4())[:8], "class_id": cid, "title": title, "type": mtype, "link": link, "uploaded": str(date.today())}])
                    data["materials"] = pd.concat([data["materials"], new], ignore_index=True)
                    st.success("Added")
                    st.rerun()
        if not data["materials"].empty:
            st.dataframe(data["materials"], use_container_width=True, hide_index=True)

    # Attendance
    with tabs[5]:
        st.header("Attendance")
        if role in ["SchoolAdmin", "Teacher"] and not data["students"].empty and not data["classes"].empty:
            with st.form("att"):
                sname = st.selectbox("Student", data["students"]["name"].tolist())
                cname = st.selectbox("Class", data["classes"]["name"].tolist())
                adate = st.date_input("Date", date.today())
                status = st.selectbox("Status", ["Present", "Absent", "Late"])
                if st.form_submit_button("Record"):
                    sid = data["students"][data["students"]["name"] == sname]["id"].iloc[0]
                    cid = data["classes"][data["classes"]["name"] == cname]["id"].iloc[0]
                    new = pd.DataFrame([{"id": str(uuid.uuid4())[:8], "student_id": sid, "class_id": cid, "date": str(adate), "status": status}])
                    data["attendance"] = pd.concat([data["attendance"], new], ignore_index=True)
                    st.success("Recorded")
                    st.rerun()
        if not data["attendance"].empty:
            st.dataframe(data["attendance"], use_container_width=True, hide_index=True)

    # Grades
    with tabs[6]:
        st.header("Grades")
        if role in ["SchoolAdmin", "Teacher"] and not data["students"].empty and not data["classes"].empty:
            with st.form("grade"):
                sname = st.selectbox("Student", data["students"]["name"].tolist(), key="gs")
                cname = st.selectbox("Class", data["classes"]["name"].tolist(), key="gc")
                score = st.number_input("Score", 0.0, 100.0, 75.0)
                term = st.selectbox("Term", ["Term 1", "Term 2", "Term 3"])
                if st.form_submit_button("Save Grade"):
                    sid = data["students"][data["students"]["name"] == sname]["id"].iloc[0]
                    cid = data["classes"][data["classes"]["name"] == cname]["id"].iloc[0]
                    new = pd.DataFrame([{"id": str(uuid.uuid4())[:8], "student_id": sid, "class_id": cid, "score": score, "term": term}])
                    data["grades"] = pd.concat([data["grades"], new], ignore_index=True)
                    st.success("Saved")
                    st.rerun()
        if not data["grades"].empty:
            st.dataframe(data["grades"], use_container_width=True, hide_index=True)
            st.metric("Average", f"{data['grades']['score'].mean():.1f}")
