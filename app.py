import streamlit as st
import pandas as pd
from datetime import date, datetime
import uuid

# Safe initialization — always ensure keys exist
def init_data():
    if "students" not in st.session_state:
        st.session_state.students = pd.DataFrame([
            {"id": "s001", "name": "Alice Johnson", "grade_level": "Grade 10", "email": "alice@school.edu", "parent_contact": "555-0101"},
            {"id": "s002", "name": "Bob Smith", "grade_level": "Grade 10", "email": "bob@school.edu", "parent_contact": "555-0102"},
            {"id": "s003", "name": "Carol White", "grade_level": "Grade 11", "email": "carol@school.edu", "parent_contact": "555-0103"},
            {"id": "s004", "name": "David Brown", "grade_level": "Grade 9", "email": "david@school.edu", "parent_contact": "555-0104"},
        ])
    if "teachers" not in st.session_state:
        st.session_state.teachers = pd.DataFrame([
            {"id": "t001", "name": "Ms. Emily Clark", "subject": "Mathematics", "email": "emily@school.edu"},
            {"id": "t002", "name": "Mr. James Wilson", "subject": "Science", "email": "james@school.edu"},
            {"id": "t003", "name": "Mrs. Sarah Lee", "subject": "English", "email": "sarah@school.edu"},
        ])
    if "classes" not in st.session_state:
        st.session_state.classes = pd.DataFrame([
            {"id": "c001", "name": "Math 10A", "subject": "Mathematics", "teacher_id": "t001", "room": "Room 201"},
            {"id": "c002", "name": "Science 10B", "subject": "Science", "teacher_id": "t002", "room": "Lab 1"},
            {"id": "c003", "name": "English 11", "subject": "English", "teacher_id": "t003", "room": "Room 105"},
        ])
    if "attendance" not in st.session_state:
        st.session_state.attendance = pd.DataFrame([
            {"id": "a001", "student_id": "s001", "class_id": "c001", "date": str(date.today()), "status": "Present"},
            {"id": "a002", "student_id": "s002", "class_id": "c001", "date": str(date.today()), "status": "Absent"},
        ])
    if "grades" not in st.session_state:
        st.session_state.grades = pd.DataFrame([
            {"id": "g001", "student_id": "s001", "class_id": "c001", "score": 92.5, "term": "Term 1"},
            {"id": "g002", "student_id": "s002", "class_id": "c001", "score": 78.0, "term": "Term 1"},
            {"id": "g003", "student_id": "s001", "class_id": "c002", "score": 88.0, "term": "Term 1"},
        ])
    if "timetable" not in st.session_state:
        st.session_state.timetable = pd.DataFrame([
            {"id": "tt001", "class_id": "c001", "day": "Monday", "start_time": "08:00", "end_time": "09:00", "room": "Room 201"},
            {"id": "tt002", "class_id": "c001", "day": "Wednesday", "start_time": "08:00", "end_time": "09:00", "room": "Room 201"},
            {"id": "tt003", "class_id": "c002", "day": "Tuesday", "start_time": "10:00", "end_time": "11:00", "room": "Lab 1"},
            {"id": "tt004", "class_id": "c003", "day": "Thursday", "start_time": "09:00", "end_time": "10:00", "room": "Room 105"},
        ])
    if "materials" not in st.session_state:
        st.session_state.materials = pd.DataFrame([
            {"id": "m001", "class_id": "c001", "title": "Algebra Basics", "type": "PDF", "link": "https://example.com/algebra.pdf", "uploaded": str(date.today())},
            {"id": "m002", "class_id": "c002", "title": "Lab Safety Video", "type": "Video", "link": "https://example.com/safety.mp4", "uploaded": str(date.today())},
            {"id": "m003", "class_id": "c003", "title": "Essay Writing Guide", "type": "Document", "link": "https://example.com/essay.docx", "uploaded": str(date.today())},
        ])
    if "users" not in st.session_state:
        st.session_state.users = {
            "admin": {"password": "admin123", "role": "Admin"},
            "teacher": {"password": "teach123", "role": "Teacher"},
            "student": {"password": "stud123", "role": "Student"},
        }

init_data()

# Theme
st.markdown("""
<style>
    .main { background-color: #f4f6f9; }
    h1, h2, h3 { color: #1a365d; font-weight: 700; }
    .stMetric { background: white; padding: 16px; border-radius: 12px; box-shadow: 0 2px 8px rgba(0,0,0,0.06); border-left: 4px solid #e8624d; }
    div[data-testid="stTabs"] button { font-weight: 600; font-size: 16px; }
    .stButton>button { background-color: #e8624d; color: white; border-radius: 8px; border: none; }
    .stButton>button:hover { background-color: #d4513c; }
</style>
""", unsafe_allow_html=True)

st.set_page_config(page_title="School Management System", layout="wide", page_icon="🏫")

# Login
if "logged_in" not in st.session_state:
    st.session_state.logged_in = False
    st.session_state.role = None
    st.session_state.username = None

if not st.session_state.logged_in:
    st.title("🏫 School Management System")
    st.markdown("### Welcome — Please log in")
    col1, col2, col3 = st.columns([1, 2, 1])
    with col2:
        with st.form("login"):
            username = st.text_input("Username")
            password = st.text_input("Password", type="password")
            if st.form_submit_button("Login", use_container_width=True):
                user = st.session_state.users.get(username)
                if user and user["password"] == password:
                    st.session_state.logged_in = True
                    st.session_state.role = user["role"]
                    st.session_state.username = username
                    st.rerun()
                else:
                    st.error("Invalid username or password")
        st.info("**Demo Accounts**  \nAdmin: `admin` / `admin123`  \nTeacher: `teacher` / `teach123`  \nStudent: `student` / `stud123`")
    st.stop()

# Sidebar
with st.sidebar:
    st.markdown(f"### 👋 Hello, {st.session_state.username}")
    st.caption(f"Role: **{st.session_state.role}**")
    if st.button("Logout", use_container_width=True):
        for key in list(st.session_state.keys()):
            del st.session_state[key]
        st.rerun()
    st.divider()
    st.caption("In-memory demo • Data lasts for this session")

st.title("🏫 School Management System")
st.caption("Students • Attendance • Grades • Timetable • Online Learning")

tabs = st.tabs(["Dashboard", "Students", "Classes & Teachers", "Timetable", "Online Learning", "Attendance", "Grades"])

# Dashboard
with tabs[0]:
    st.header("Dashboard")
    students = st.session_state.students
    teachers = st.session_state.teachers
    classes = st.session_state.classes
    attendance = st.session_state.attendance
    grades = st.session_state.grades
    materials = st.session_state.materials

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Students", len(students))
    c2.metric("Teachers", len(teachers))
    c3.metric("Classes", len(classes))
    c4.metric("Materials", len(materials))

    if not grades.empty:
        st.metric("Average Score", f"{grades['score'].mean():.1f}")

    col_a, col_b = st.columns(2)
    with col_a:
        st.subheader("Recent Students")
        st.dataframe(students[["name", "grade_level", "email"]], use_container_width=True, hide_index=True)
    with col_b:
        st.subheader("Today’s Timetable")
        today = datetime.now().strftime("%A")
        today_tt = st.session_state.timetable[st.session_state.timetable["day"] == today]
        if not today_tt.empty:
            class_map = classes.set_index("id")["name"].to_dict()
            today_tt = today_tt.copy()
            today_tt["class"] = today_tt["class_id"].map(class_map)
            st.dataframe(today_tt[["class", "start_time", "end_time", "room"]], use_container_width=True, hide_index=True)
        else:
            st.info("No classes scheduled today")

# Students
with tabs[1]:
    st.header("Student Management")
    can_edit = st.session_state.role in ["Admin", "Teacher"]
    if can_edit:
        with st.form("add_student", clear_on_submit=True):
            c1, c2 = st.columns(2)
            name = c1.text_input("Full Name")
            grade_level = c2.selectbox("Grade Level", [f"Grade {i}" for i in range(1, 13)])
            email = c1.text_input("Email")
            parent = c2.text_input("Parent Contact")
            if st.form_submit_button("Add Student", use_container_width=True) and name:
                new_row = pd.DataFrame([{
                    "id": str(uuid.uuid4())[:8],
                    "name": name,
                    "grade_level": grade_level,
                    "email": email,
                    "parent_contact": parent
                }])
                st.session_state.students = pd.concat([st.session_state.students, new_row], ignore_index=True)
                st.success(f"Added {name}")
                st.rerun()

    students = st.session_state.students
    if not students.empty:
        st.dataframe(students, use_container_width=True, hide_index=True)
        if can_edit and not students.empty:
            to_delete = st.selectbox("Delete student", students["name"].tolist())
            if st.button("Delete Selected"):
                st.session_state.students = students[students["name"] != to_delete]
                st.success("Deleted")
                st.rerun()

# Classes & Teachers
with tabs[2]:
    st.header("Classes & Teachers")
    can_edit = st.session_state.role == "Admin"
    col1, col2 = st.columns(2)

    with col1:
        st.subheader("Teachers")
        if can_edit:
            with st.form("add_teacher", clear_on_submit=True):
                t_name = st.text_input("Name")
                t_subject = st.text_input("Subject")
                t_email = st.text_input("Email")
                if st.form_submit_button("Add Teacher") and t_name:
                    new_row = pd.DataFrame([{
                        "id": str(uuid.uuid4())[:8],
                        "name": t_name,
                        "subject": t_subject,
                        "email": t_email
                    }])
                    st.session_state.teachers = pd.concat([st.session_state.teachers, new_row], ignore_index=True)
                    st.success("Teacher added")
                    st.rerun()
        if not st.session_state.teachers.empty:
            st.dataframe(st.session_state.teachers, use_container_width=True, hide_index=True)

    with col2:
        st.subheader("Classes")
        if can_edit:
            with st.form("add_class", clear_on_submit=True):
                c_name = st.text_input("Class Name")
                c_subject = st.text_input("Subject")
                room = st.text_input("Room")
                teacher_opts = ["None"] + st.session_state.teachers["name"].tolist() if not st.session_state.teachers.empty else ["None"]
                selected = st.selectbox("Teacher", teacher_opts)
                if st.form_submit_button("Add Class") and c_name:
                    teacher_id = None
                    if selected != "None" and not st.session_state.teachers.empty:
                        teacher_id = st.session_state.teachers[st.session_state.teachers["name"] == selected]["id"].iloc[0]
                    new_row = pd.DataFrame([{
                        "id": str(uuid.uuid4())[:8],
                        "name": c_name,
                        "subject": c_subject,
                        "teacher_id": teacher_id,
                        "room": room
                    }])
                    st.session_state.classes = pd.concat([st.session_state.classes, new_row], ignore_index=True)
                    st.success("Class added")
                    st.rerun()
        if not st.session_state.classes.empty:
            st.dataframe(st.session_state.classes, use_container_width=True, hide_index=True)

# Timetable
with tabs[3]:
    st.header("Timetable")
    can_edit = st.session_state.role in ["Admin", "Teacher"]
    if can_edit and not st.session_state.classes.empty:
        with st.form("add_timetable", clear_on_submit=True):
            class_opts = st.session_state.classes["name"].tolist()
            class_name = st.selectbox("Class", class_opts)
            day = st.selectbox("Day", ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"])
            c1, c2 = st.columns(2)
            start = c1.text_input("Start Time (HH:MM)", "08:00")
            end = c2.text_input("End Time (HH:MM)", "09:00")
            room = st.text_input("Room")
            if st.form_submit_button("Add to Timetable") and class_name:
                cid = st.session_state.classes[st.session_state.classes["name"] == class_name]["id"].iloc[0]
                new_row = pd.DataFrame([{
                    "id": str(uuid.uuid4())[:8],
                    "class_id": cid,
                    "day": day,
                    "start_time": start,
                    "end_time": end,
                    "room": room
                }])
                st.session_state.timetable = pd.concat([st.session_state.timetable, new_row], ignore_index=True)
                st.success("Timetable entry added")
                st.rerun()

    tt = st.session_state.timetable.copy()
    if not tt.empty:
        class_map = st.session_state.classes.set_index("id")["name"].to_dict()
        tt["class"] = tt["class_id"].map(class_map)
        st.dataframe(tt[["class", "day", "start_time", "end_time", "room"]], use_container_width=True, hide_index=True)
    else:
        st.info("No timetable entries yet")

# Online Learning
with tabs[4]:
    st.header("Online Learning Materials")
    can_edit = st.session_state.role in ["Admin", "Teacher"]
    if can_edit and not st.session_state.classes.empty:
        with st.form("add_material", clear_on_submit=True):
            class_opts = st.session_state.classes["name"].tolist()
            class_name = st.selectbox("Class", class_opts)
            title = st.text_input("Title")
            mat_type = st.selectbox("Type", ["PDF", "Video", "Document", "Link", "Quiz"])
            link = st.text_input("Link / URL")
            if st.form_submit_button("Upload Material") and title and link:
                cid = st.session_state.classes[st.session_state.classes["name"] == class_name]["id"].iloc[0]
                new_row = pd.DataFrame([{
                    "id": str(uuid.uuid4())[:8],
                    "class_id": cid,
                    "title": title,
                    "type": mat_type,
                    "link": link,
                    "uploaded": str(date.today())
                }])
                st.session_state.materials = pd.concat([st.session_state.materials, new_row], ignore_index=True)
                st.success("Material added")
                st.rerun()

    mats = st.session_state.materials.copy()
    if not mats.empty:
        class_map = st.session_state.classes.set_index("id")["name"].to_dict()
        mats["class"] = mats["class_id"].map(class_map)
        for _, row in mats.iterrows():
            st.markdown(f"**{row['title']}** · {row['type']} · {row['class']}")
            st.markdown(f"[Open Material]({row['link']}) · Uploaded: {row['uploaded']}")
            st.divider()
    else:
        st.info("No learning materials yet")

# Attendance
with tabs[5]:
    st.header("Attendance")
    can_record = st.session_state.role in ["Admin", "Teacher"]
    students = st.session_state.students
    classes = st.session_state.classes
    if students.empty or classes.empty:
        st.warning("Add students and classes first.")
    else:
        if can_record:
            with st.form("att_form", clear_on_submit=True):
                student = st.selectbox("Student", students["name"].tolist())
                class_name = st.selectbox("Class", classes["name"].tolist())
                att_date = st.date_input("Date", value=date.today())
                status = st.selectbox("Status", ["Present", "Absent", "Late", "Excused"])
                if st.form_submit_button("Record Attendance"):
                    sid = students[students["name"] == student]["id"].iloc[0]
                    cid = classes[classes["name"] == class_name]["id"].iloc[0]
                    new_row = pd.DataFrame([{
                        "id": str(uuid.uuid4())[:8],
                        "student_id": sid,
                        "class_id": cid,
                        "date": str(att_date),
                        "status": status
                    }])
                    st.session_state.attendance = pd.concat([st.session_state.attendance, new_row], ignore_index=True)
                    st.success("Recorded")
                    st.rerun()

        att = st.session_state.attendance
        if not att.empty:
            st.dataframe(att, use_container_width=True, hide_index=True)

# Grades
with tabs[6]:
    st.header("Grades")
    can_edit_grades = st.session_state.role in ["Admin", "Teacher"]
    students = st.session_state.students
    classes = st.session_state.classes
    if students.empty or classes.empty:
        st.warning("Add students and classes first.")
    else:
        if can_edit_grades:
            with st.form("grade_form", clear_on_submit=True):
                student = st.selectbox("Student", students["name"].tolist(), key="gs")
                class_name = st.selectbox("Class", classes["name"].tolist(), key="gc")
                score = st.number_input("Score", 0.0, 100.0, 80.0)
                term = st.selectbox("Term", ["Term 1", "Term 2", "Term 3", "Final"])
                if st.form_submit_button("Save Grade"):
                    sid = students[students["name"] == student]["id"].iloc[0]
                    cid = classes[classes["name"] == class_name]["id"].iloc[0]
                    new_row = pd.DataFrame([{
                        "id": str(uuid.uuid4())[:8],
                        "student_id": sid,
                        "class_id": cid,
                        "score": score,
                        "term": term
                    }])
                    st.session_state.grades = pd.concat([st.session_state.grades, new_row], ignore_index=True)
                    st.success("Grade saved")
                    st.rerun()

        grades = st.session_state.grades
        if not grades.empty:
            st.dataframe(grades, use_container_width=True, hide_index=True)
            st.metric("Average Score", f"{grades['score'].mean():.1f}")
