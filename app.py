import streamlit as st
import pandas as pd
from datetime import date
import uuid

# Initialize session state data (persists during the session)
if "initialized" not in st.session_state:
    st.session_state.students = pd.DataFrame([
        {"id": "s001", "name": "Alice Johnson", "grade_level": "Grade 10", "email": "alice@school.edu"},
        {"id": "s002", "name": "Bob Smith", "grade_level": "Grade 10", "email": "bob@school.edu"},
        {"id": "s003", "name": "Carol White", "grade_level": "Grade 11", "email": "carol@school.edu"},
        {"id": "s004", "name": "David Brown", "grade_level": "Grade 9", "email": "david@school.edu"},
    ])
    st.session_state.teachers = pd.DataFrame([
        {"id": "t001", "name": "Ms. Emily Clark", "subject": "Mathematics", "email": "emily@school.edu"},
        {"id": "t002", "name": "Mr. James Wilson", "subject": "Science", "email": "james@school.edu"},
    ])
    st.session_state.classes = pd.DataFrame([
        {"id": "c001", "name": "Math 10A", "subject": "Mathematics", "teacher_id": "t001"},
        {"id": "c002", "name": "Science 10B", "subject": "Science", "teacher_id": "t002"},
    ])
    st.session_state.attendance = pd.DataFrame([
        {"id": "a001", "student_id": "s001", "class_id": "c001", "date": str(date.today()), "status": "Present"},
        {"id": "a002", "student_id": "s002", "class_id": "c001", "date": str(date.today()), "status": "Absent"},
    ])
    st.session_state.grades = pd.DataFrame([
        {"id": "g001", "student_id": "s001", "class_id": "c001", "score": 92.5, "term": "Term 1"},
        {"id": "g002", "student_id": "s002", "class_id": "c001", "score": 78.0, "term": "Term 1"},
    ])
    st.session_state.users = {
        "admin": {"password": "admin123", "role": "Admin"},
        "teacher": {"password": "teach123", "role": "Teacher"},
        "student": {"password": "stud123", "role": "Student"},
    }
    st.session_state.initialized = True

# Custom theme
st.markdown("""
<style>
    .main { background-color: #f8f9fa; }
    h1 { color: #0f1b2d; }
    .stMetric { background-color: white; padding: 15px; border-radius: 10px; box-shadow: 0 2px 4px rgba(0,0,0,0.05); }
    div[data-testid="stTabs"] button { font-weight: 600; }
    .stButton>button { background-color: #e8624d; color: white; border-radius: 8px; }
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
    st.subheader("Login")
    with st.form("login"):
        username = st.text_input("Username")
        password = st.text_input("Password", type="password")
        submitted = st.form_submit_button("Login")
        if submitted:
            user = st.session_state.users.get(username)
            if user and user["password"] == password:
                st.session_state.logged_in = True
                st.session_state.role = user["role"]
                st.session_state.username = username
                st.rerun()
            else:
                st.error("Invalid credentials")
    st.info("**Demo accounts**  \nAdmin: `admin` / `admin123`  \nTeacher: `teacher` / `teach123`  \nStudent: `student` / `stud123`")
    st.stop()

# Main app
st.title("🏫 School Management System")
st.caption(f"Logged in as **{st.session_state.username}** ({st.session_state.role})")

if st.sidebar.button("Logout"):
    st.session_state.logged_in = False
    st.session_state.role = None
    st.session_state.username = None
    st.rerun()

tab1, tab2, tab3, tab4, tab5 = st.tabs(["Dashboard", "Students", "Teachers & Classes", "Attendance", "Grades"])

# Dashboard
with tab1:
    st.header("Dashboard")
    students = st.session_state.students
    teachers = st.session_state.teachers
    classes = st.session_state.classes
    attendance = st.session_state.attendance
    grades = st.session_state.grades

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Students", len(students))
    c2.metric("Teachers", len(teachers))
    c3.metric("Classes", len(classes))
    c4.metric("Attendance Records", len(attendance))

    if not grades.empty:
        st.metric("Average Score", f"{grades['score'].mean():.1f}")

    if not students.empty:
        st.subheader("Students")
        st.dataframe(students, use_container_width=True, hide_index=True)

# Students
with tab2:
    st.header("Student Management")
    can_edit = st.session_state.role in ["Admin", "Teacher"]
    if can_edit:
        with st.form("add_student", clear_on_submit=True):
            name = st.text_input("Full Name")
            grade_level = st.selectbox("Grade Level", [f"Grade {i}" for i in range(1, 13)])
            email = st.text_input("Email")
            if st.form_submit_button("Add Student") and name:
                new_row = pd.DataFrame([{
                    "id": str(uuid.uuid4())[:8],
                    "name": name,
                    "grade_level": grade_level,
                    "email": email
                }])
                st.session_state.students = pd.concat([st.session_state.students, new_row], ignore_index=True)
                st.success(f"Added {name}")
                st.rerun()

    students = st.session_state.students
    if not students.empty:
        st.dataframe(students, use_container_width=True, hide_index=True)
        if can_edit:
            to_delete = st.selectbox("Delete student", students["name"].tolist())
            if st.button("Delete Selected"):
                st.session_state.students = students[students["name"] != to_delete]
                st.success("Deleted")
                st.rerun()
    else:
        st.info("No students yet.")

# Teachers & Classes
with tab3:
    st.header("Teachers & Classes")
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
                        "teacher_id": teacher_id
                    }])
                    st.session_state.classes = pd.concat([st.session_state.classes, new_row], ignore_index=True)
                    st.success("Class added")
                    st.rerun()
        if not st.session_state.classes.empty:
            st.dataframe(st.session_state.classes, use_container_width=True, hide_index=True)

# Attendance
with tab4:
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
                if st.form_submit_button("Record"):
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
        else:
            st.info("No attendance records yet.")

# Grades
with tab5:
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
        else:
            st.info("No grades yet.")

st.sidebar.info("In-memory mode — data lasts for this session")
st.sidebar.caption("Sample data loaded automatically")
