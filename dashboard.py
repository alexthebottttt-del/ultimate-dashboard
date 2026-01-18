import streamlit as st
import sqlite3, hashlib, time, os, requests
from datetime import datetime, timedelta, timezone
import pandas as pd
from fpdf import FPDF
from io import BytesIO

# ================== CONFIG ==================
DB = "app.db"
SLA_MIN = 10
SESSION_TIMEOUT = 1800
RATE_LIMIT_SECONDS = 30
AUTO_ESCALATION_MIN = 60
OPENAI_KEY = os.getenv("OPENAI_API_KEY")
DISCORD_WEBHOOK = os.getenv("DISCORD_WEBHOOK_URL")
OAUTH_ENABLED = False

USERS = {
    "admin": ("admin123", "admin"),
    "staff": ("staff123", "staff"),
    "viewer": ("viewer123", "viewer")
}

TAGS = ["Billing", "Bug", "Support", "Other"]
BACKGROUND_IMAGE = "https://cdn.discordapp.com/attachments/1426957480428175475/1462322535675854969/IMG_3150.png?ex=696dc57d&is=696c73fd&hm=4e4148824836b82bc77c0bd6568731cbc63eab9252915dfa54e77a60ba92eb5a&"

# ================== PAGE SETUP ==================
st.set_page_config("Ultimate Ticket Dashboard", "🎟️", layout="wide")
st.markdown(f"""
<style>
/* Background image */
.stApp {{
background-image: url("{BACKGROUND_IMAGE}");
background-size: cover;
background-position: center;
background-attachment: fixed;
}}

/* White text for everything */
body, .stApp, .css-ffhzg2, .css-1d391kg, .stMarkdown, .stText, .stButton button {{
    color: white !important;
}}

/* Expander title white */
.st-expander .stMarkdown h2 {{
    color: white !important;
}}

/* Metrics boxes white text */
.css-1kyxreq .css-10trblm, .css-1kyxreq .css-1v3fvcr {{
    color: white !important;
}}

/* Table text white */
.stDataFrame td, .stDataFrame th {{
    color: white !important;
}}
</style>
""", unsafe_allow_html=True)

# ================== HELPERS ==================
def hash_pwd(p): return hashlib.sha256(p.encode()).hexdigest()
def now(): return datetime.now(timezone.utc).isoformat()

# Persistent DB connection
if "conn" not in st.session_state:
    st.session_state.conn = sqlite3.connect(DB, check_same_thread=False)
conn = st.session_state.conn
c = conn.cursor()

def discord_notify(msg):
    if DISCORD_WEBHOOK:
        try: requests.post(DISCORD_WEBHOOK, json={"content": msg}, timeout=3)
        except: pass

def ai_summary(text):
    if not OPENAI_KEY: return None
    try:
        import openai
        openai.api_key = OPENAI_KEY
        r = openai.ChatCompletion.create(
            model="gpt-3.5-turbo",
            messages=[{"role":"system","content":"Summarize this support ticket briefly."},
                      {"role":"user","content":text}],
            max_tokens=80
        )
        return r.choices[0].message.content.strip()
    except: return None

def audit(user, action, ticket=None):
    conn.execute(
        "INSERT INTO audit (user, action, ticket, time) VALUES (?,?,?,?)",
        (user, action, ticket, now())
    )
    conn.commit()

# ================== INIT DB ==================
c.execute("""CREATE TABLE IF NOT EXISTS tickets (
id TEXT PRIMARY KEY,
creator TEXT,
type TEXT,
status TEXT,
priority TEXT,
tags TEXT,
created_at TEXT,
closed_at TEXT,
claimed_by TEXT,
ai_summary TEXT
)""")
c.execute("""CREATE TABLE IF NOT EXISTS messages (
id INTEGER PRIMARY KEY AUTOINCREMENT,
ticket_id TEXT,
author TEXT,
content TEXT,
time TEXT
)""")
c.execute("""CREATE TABLE IF NOT EXISTS audit (
id INTEGER PRIMARY KEY AUTOINCREMENT,
user TEXT,
action TEXT,
ticket TEXT,
time TEXT
)""")
c.execute("""CREATE TABLE IF NOT EXISTS rate_limit (
user TEXT PRIMARY KEY,
last_time TEXT
)""")
conn.commit()

# ================== AUTH ==================
if "auth" not in st.session_state: st.session_state.auth=False

if not st.session_state.auth:
    st.title("🔐 Login")
    u = st.text_input("Username")
    p = st.text_input("Password", type="password")
    if st.button("Login"):
        if u in USERS and hash_pwd(p) == hash_pwd(USERS[u][0]):
            st.session_state.auth = True
            st.session_state.user = u
            st.session_state.role = USERS[u][1]
            st.session_state.last = time.time()
            audit(u, "login")
            st.rerun()
        else:
            st.error("Invalid credentials")
    st.stop()

if time.time()-st.session_state.last > SESSION_TIMEOUT:
    st.session_state.auth=False
    st.rerun()
st.session_state.last=time.time()

st.title("🎟️ Ultimate Ticket Dashboard")
st.caption(f"Logged in as **{st.session_state.user}** ({st.session_state.role})")
if st.button("Logout"):
    audit(st.session_state.user, "logout")
    st.session_state.auth=False
    st.rerun()

# ================== LOAD DATA ==================
df = pd.read_sql("SELECT * FROM tickets", conn)

if not df.empty:
    # Convert to timezone-aware datetime
    df["created_at"] = pd.to_datetime(df["created_at"], errors='coerce', utc=True)

open_t = df[df.status!="Closed"] if not df.empty else pd.DataFrame()
closed_t = df[df.status=="Closed"] if not df.empty else pd.DataFrame()
now_utc = pd.Timestamp.now(tz='UTC')

# SLA breaches
if not df.empty:
    sla_breach = df[
        (df.status!="Closed") &
        ((now_utc - df["created_at"]).dt.total_seconds()/60 > SLA_MIN)
    ]
else:
    sla_breach = pd.DataFrame()

# ================== METRICS ==================
cols = st.columns(4)
cols[0].metric("Total Tickets", len(df))
cols[1].metric("Open Tickets", len(open_t))
cols[2].metric("Closed Tickets", len(closed_t))
cols[3].metric("SLA Breaches", len(sla_breach))
st.divider()

# ================== CREATE TICKET ==================
if st.session_state.role!="viewer":
    with st.expander("➕ Create Ticket"):
        tid = st.text_input("Ticket ID")
        creator = st.text_input("Creator")
        ttype = st.selectbox("Type", ["Support","Claim","Bug","Other"])
        tags = st.multiselect("Tags", TAGS)
        priority = st.selectbox("Priority", ["Normal","High","Critical"])
        last_time = conn.execute("SELECT last_time FROM rate_limit WHERE user=?", (st.session_state.user,)).fetchone()
        allow_create = True
        if last_time and datetime.fromisoformat(last_time[0]) + timedelta(seconds=RATE_LIMIT_SECONDS) > datetime.now(timezone.utc):
            allow_create = False
        if st.button("Create Ticket") and allow_create:
            conn.execute("INSERT INTO tickets VALUES (?,?,?,?,?,?,?,?,?,?)",
                         (tid, creator, ttype, "Unclaimed", priority, ",".join(tags),
                          now(), None, None, None))
            conn.execute("REPLACE INTO rate_limit VALUES (?,?)",(st.session_state.user, now()))
            conn.commit()
            audit(st.session_state.user,"create_ticket",tid)
            discord_notify(f"🎟️ Ticket created: **{tid}** ({ttype})")
            st.success("Ticket created")
            st.rerun()
        elif not allow_create:
            st.warning(f"⏳ Please wait {RATE_LIMIT_SECONDS}s before creating a new ticket.")

# ================== TICKETS ==================
st.subheader("🎫 Tickets")
for _, t in df.iterrows():
    age=(datetime.now(timezone.utc)-t.created_at).total_seconds()/60 if pd.notnull(t.created_at) else 0
    auto_priority = "🔥 HIGH" if age > AUTO_ESCALATION_MIN else t.priority
    with st.expander(f"{t.id} | {t.status} | {auto_priority} | Tags: {t.tags}"):
        st.write(t)
        msgs = pd.read_sql("SELECT * FROM messages WHERE ticket_id=?", conn, params=(t.id,))
        combined_text=""
        for _, m in msgs.iterrows():
            combined_text+=f"{m.author}: {m.content}\n"
            st.markdown(f"**{m.author}**: {m.content}")
        if st.session_state.role!="viewer":
            ns = st.selectbox("Status", ["Unclaimed","Claimed","In Progress","Closed"],
                              index=["Unclaimed","Claimed","In Progress","Closed"].index(t.status), key=f"s{t.id}")
            if st.button("Apply", key=f"a{t.id}"):
                summary=None
                if ns=="Closed":
                    summary=ai_summary(combined_text)
                    discord_notify(f"✅ Ticket closed: **{t.id}**")
                conn.execute("UPDATE tickets SET status=?, closed_at=?, ai_summary=?, priority=? WHERE id=?",
                             (ns, now() if ns=="Closed" else None, summary, auto_priority, t.id))
                conn.commit()
                audit(st.session_state.user,"update_ticket",t.id)
                st.rerun()
        if t.ai_summary:
            st.info(f"🧠 AI Summary: {t.ai_summary}")
        if st.button("📄 Export PDF", key=f"p{t.id}"):
            pdf=FPDF(); pdf.add_page(); pdf.set_font("Arial","",12)
            pdf.cell(0,10,f"Ticket {t.id}",ln=True)
            for _, m in msgs.iterrows(): pdf.multi_cell(0,8,f"{m.author}: {m.content}")
            buf=BytesIO(); pdf.output(buf); buf.seek(0)
            st.download_button("Download", buf, f"{t.id}.pdf")

# ================== STAFF LEADERBOARD ==================
if st.session_state.role!="viewer":
    st.subheader("🏆 Staff Performance")
    leaderboard=pd.read_sql("""
        SELECT claimed_by AS staff, COUNT(*) AS tickets_closed
        FROM tickets WHERE status='Closed' AND claimed_by IS NOT NULL
        GROUP BY claimed_by ORDER BY tickets_closed DESC
    """, conn)
    st.table(leaderboard)

# ================== ADMIN ==================
if st.session_state.role=="admin":
    st.subheader("🧾 Audit Log")
    st.dataframe(pd.read_sql("SELECT * FROM audit ORDER BY id DESC", conn))

st.caption("🔥 Ultimate One-File Dashboard — Fully Updated, White Text, Mobile-Friendly, Auto-Escalation, Rate-Limit Ready, Custom Background")
