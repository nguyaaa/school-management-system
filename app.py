"""Multi-School Management System — Supabase Version

Permanent cloud storage with Supabase (free Postgres).
Bulk SMS via Africa's Talking.

Setup:
1. Create a free project at https://supabase.com
2. Run the SQL below in the Supabase SQL Editor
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
    """Send bulk SMS via Africa's Talking."""
    if not AT_API_KEY:
        return {"success": False, "error": "SMS not configured. Add AT_USERNAME and AT_API_KEY in Streamlit Secrets."}
    if not recipients:
        return {"success": False, "error": "No recipients selected."}
    # Clean numbers (remove spaces, ensure they start with country code)
    clean = []
    for r in recipients:
        r = r.strip().replace(" ", "").replace("-", "")
        if r.startswith("0"):
            r = "254" + r[1:]  # Kenya default
        elif not r.startswith("+") and not r.startswith("254"):
            r = "254" + r
        clean.append(r)
    try:
        import africastalking
        africastalking.initialize(AT_USERNAME, AT_API_KEY)
        sms = africastalking.SMS
        response = sms.send(message, clean)
        # Log it
        try:
            sb.table("sms_log").insert({
                "id": str(uuid.uuid4())[:8],
                "school_id": school_id or "",
                "recipients": ",".join(clean),
                "message": message,
                "sent_at": str(date.today()),
                "status": "sent"
            }).execute()
        except Exception:
            pass  # don't fail if logging fails
        return {"success": True, "response": response, "count": len(clean)}
    except Exception as e:
        return {"success": False, "error": str(e)}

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
        st.caption("Type phone numbers below (e.g. 254732958817) or select from existing students/teachers.")
        message = st.text_area("Message", placeholder="Type your SMS message here...")
        
        # Manual entry (primary way)
        manual = st.text_area("Phone numbers (one per line or comma separated)", 
                              placeholder="254732958817\n2547xxxxxxxx", height=100)
        
        # Optional: select from existing
        studs = sb.table("students").select("phone").execute().data
        teaches = sb.table("teachers").select("phone").execute().data
        phones = [p["phone"] for p in studs + teaches if p.get("phone")]
        selected = st.multiselect("Or select from saved contacts (optional)", list(set(phones))) if phones else []
        
        recipients = selected[:]
        if manual:
            for line in manual.replace(",", "\n").split("\n"):
                num = line.strip()
                if num:
                    recipients.append(num)
        
        if st.button("Send SMS", type="primary"):
            if not message:
                st.error("Please type a message.")
            elif not recipients:
                st.error("Please enter at least one phone number.")
            else:
                result = send_bulk_sms(recipients, message)
                if result["success"]:
                    st.success(f"SMS sent to {result.get('count', len(recipients))} number(s)!")
                else:
                    st.error(result["error"])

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
        students = sb.table("students").select("id,name").eq("school_id", school_id).execute().data
        if students:
            with st.form("grade"):
                sid = st.selectbox("Student", [s["id"] for s in students], format_func=lambda i: next(s["name"] for s in students if s["id"]==i), key="gs")
                score = st.number_input("Score", 0.0, 100.0, 75.0)
                term = st.selectbox("Term", ["Term 1", "Term 2", "Term 3"])
                if st.form_submit_button("Save"):
                    sb.table("grades").insert({
                        "id": str(uuid.uuid4())[:8],
                        "school_id": school_id,
                        "student_id": sid,
                        "score": score,
                        "term": term
                    }).execute()
                    st.success("Saved")
                    st.rerun()
        grades = sb.table("grades").select("*").eq("school_id", school_id).execute().data
        if grades:
            st.dataframe(pd.DataFrame(grades), use_container_width=True, hide_index=True)

    with tabs[5]:
        st.subheader("Bulk SMS")
        st.caption("Send to students/teachers of this school or type numbers manually.")
        message = st.text_area("Message", placeholder="Type your message...")
        manual = st.text_area("Phone numbers (one per line or comma separated)", 
                              placeholder="254732958817", height=80)
        
        studs = sb.table("students").select("phone").eq("school_id", school_id).execute().data
        teaches = sb.table("teachers").select("phone").eq("school_id", school_id).execute().data
        phones = [p["phone"] for p in studs + teaches if p.get("phone")]
        selected = st.multiselect("Or select from this school", list(set(phones))) if phones else []
        
        recipients = selected[:]
        if manual:
            for line in manual.replace(",", "\n").split("\n"):
                num = line.strip()
                if num:
                    recipients.append(num)
        
        if st.button("Send SMS", type="primary"):
            if not message:
                st.error("Please type a message.")
            elif not recipients:
                st.error("Please enter at least one phone number.")
            else:
                result = send_bulk_sms(recipients, message, school_id)
                if result["success"]:
                    st.success(f"Sent to {result.get('count', len(recipients))} number(s)!")
                else:
                    st.error(result["error"])
