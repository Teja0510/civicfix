"""CivicFix demo application: Flask API, SQLite persistence, and static UI."""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from functools import wraps

from flask import Flask, g, jsonify, request, send_from_directory
from werkzeug.utils import secure_filename

ROOT = Path(__file__).resolve().parent
DB_PATH = Path(os.getenv("DATABASE_PATH", ROOT / "civicfix.db"))
UPLOAD_DIR = Path(os.getenv("STORAGE_PATH", ROOT / "uploads"))
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
APP = Flask(__name__, static_folder="static", static_url_path="/static")
APP.config["MAX_CONTENT_LENGTH"] = 8 * 1024 * 1024
app = APP  # Render's Flask runtime recognizes a top-level WSGI app.

CATEGORIES = ["WATER_SUPPLY", "ROAD_DAMAGE", "WASTE_MANAGEMENT", "DRAINAGE", "STREETLIGHT", "SANITATION", "PUBLIC_HEALTH", "PARKS", "OTHER"]
PRIORITIES = ["LOW", "MEDIUM", "HIGH", "CRITICAL"]
STATUSES = ["SUBMITTED", "UNDER_REVIEW", "ASSIGNED", "IN_PROGRESS", "ON_HOLD", "RESOLVED", "CLOSED", "REJECTED", "REOPENED"]
ROLES = ["CITIZEN", "EMPLOYEE", "DEPARTMENT_HEAD", "ADMIN", "SYSTEM_ADMIN"]
SLA_HOURS = {"CRITICAL": 4, "HIGH": 24, "MEDIUM": 72, "LOW": 120}
DEPTS = [
    ("Water Supply Department", "WATER_SUPPLY", "Pipelines, water supply and leakage"),
    ("Roads & Infrastructure", "ROAD_DAMAGE", "Roads, footpaths and public works"),
    ("Sanitation Department", "WASTE_MANAGEMENT,SANITATION", "Waste collection and sanitation"),
    ("Drainage Department", "DRAINAGE", "Storm drains and flooding"),
    ("Electrical & Streetlights", "STREETLIGHT", "Streetlights and electrical infrastructure"),
    ("Public Health Department", "PUBLIC_HEALTH", "Public health hazards"),
    ("Parks & Horticulture", "PARKS", "Parks, trees and public green spaces"),
]

def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

def demo_mode():
    default="false" if os.getenv("APP_ENV", "development").lower()=="production" else "true"
    return os.getenv("DEMO_MODE",default).lower() in ("1","true","yes","on")

def connect():
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db

def init_db():
    db = connect()
    db.executescript("""
    CREATE TABLE IF NOT EXISTS departments(id TEXT PRIMARY KEY,name TEXT UNIQUE,description TEXT,categories TEXT,is_active INTEGER DEFAULT 1,created_at TEXT);
    CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY,full_name TEXT,email TEXT UNIQUE,phone TEXT,password_hash TEXT,role TEXT,department_id TEXT REFERENCES departments(id),is_active INTEGER DEFAULT 1,created_at TEXT);
    CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY,user_id TEXT REFERENCES users(id),expires_at TEXT);
    CREATE TABLE IF NOT EXISTS complaints(id TEXT PRIMARY KEY,complaint_number TEXT UNIQUE,citizen_id TEXT REFERENCES users(id),title TEXT,description TEXT,category TEXT,ai_category TEXT,priority TEXT,ai_priority TEXT,status TEXT,department_id TEXT REFERENCES departments(id),ai_department TEXT,assigned_employee_id TEXT REFERENCES users(id),location_address TEXT,latitude REAL,longitude REAL,ai_confidence REAL,ai_explanation TEXT,risk_flags TEXT,sla_due_at TEXT,resolved_at TEXT,created_at TEXT,updated_at TEXT,attachments TEXT DEFAULT '[]',resolution TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS activities(id TEXT PRIMARY KEY,complaint_id TEXT REFERENCES complaints(id),actor_id TEXT REFERENCES users(id),activity_type TEXT,description TEXT,visibility TEXT DEFAULT 'PUBLIC',created_at TEXT);
    CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY,complaint_id TEXT REFERENCES complaints(id),department_id TEXT REFERENCES departments(id),assigned_to TEXT REFERENCES users(id),title TEXT,description TEXT,status TEXT,due_at TEXT,created_at TEXT,completed_at TEXT);
    CREATE TABLE IF NOT EXISTS notifications(id TEXT PRIMARY KEY,user_id TEXT REFERENCES users(id),complaint_id TEXT REFERENCES complaints(id),title TEXT,message TEXT,is_read INTEGER DEFAULT 0,created_at TEXT);
    CREATE TABLE IF NOT EXISTS audit_logs(id TEXT PRIMARY KEY,actor_id TEXT,action TEXT,entity_type TEXT,entity_id TEXT,details TEXT,created_at TEXT);
    CREATE TABLE IF NOT EXISTS support_requests(id TEXT PRIMARY KEY,complaint_id TEXT,from_department TEXT,to_department TEXT,reason TEXT,status TEXT,created_at TEXT);
    CREATE TABLE IF NOT EXISTS feedback(id TEXT PRIMARY KEY,complaint_id TEXT UNIQUE REFERENCES complaints(id),citizen_id TEXT REFERENCES users(id),rating INTEGER,comment TEXT,created_at TEXT);
    """)
    if "ai_department" not in {r["name"] for r in db.execute("PRAGMA table_info(complaints)")}:
        db.execute("ALTER TABLE complaints ADD COLUMN ai_department TEXT")
    if not db.execute("SELECT 1 FROM departments LIMIT 1").fetchone():
        for name, cats, desc in DEPTS:
            db.execute("INSERT INTO departments VALUES(?,?,?,?,1,?)", (str(uuid.uuid4()), name, desc, cats, now()))
    if not demo_mode():
        demo_emails=("citizen@civicfix.demo","employee@civicfix.demo","roads@civicfix.demo","head@civicfix.demo","admin@civicfix.demo","sysadmin@civicfix.demo")
        db.executemany("UPDATE users SET is_active=0 WHERE email=?",[(email,) for email in demo_emails])
        initial_email=(os.getenv("INITIAL_ADMIN_EMAIL") or "").strip().lower()
        initial_password=os.getenv("INITIAL_ADMIN_PASSWORD") or ""
        if initial_email and len(initial_password)>=16 and not db.execute("SELECT 1 FROM users WHERE role IN ('ADMIN','SYSTEM_ADMIN') AND is_active=1").fetchone():
            admin_id=str(uuid.uuid4())
            try: db.execute("INSERT INTO users VALUES(?,?,?,?,?,'ADMIN',NULL,1,?)",(admin_id,"CivicFix Administrator",initial_email,"",hash_password(initial_password),now()))
            except sqlite3.IntegrityError: pass
        db.commit(); db.close(); return
    if not db.execute("SELECT 1 FROM users LIMIT 1").fetchone():
        dep = {r["name"]: r["id"] for r in db.execute("SELECT id,name FROM departments")}
        demo = [
            ("Aarav Sharma", "citizen@civicfix.demo", "CITIZEN", None, "citizen"),
            ("Maya Patel", "employee@civicfix.demo", "EMPLOYEE", dep["Water Supply Department"], "employee"),
            ("Kabir Mehta", "roads@civicfix.demo", "EMPLOYEE", dep["Roads & Infrastructure"], "employee"),
            ("Anaya Rao", "head@civicfix.demo", "DEPARTMENT_HEAD", dep["Water Supply Department"], "head"),
            ("Ishaan Verma", "admin@civicfix.demo", "ADMIN", None, "admin"),
            ("Nisha Kapoor", "sysadmin@civicfix.demo", "SYSTEM_ADMIN", None, "admin"),
        ]
        uids = {}
        for name, email, role, dept, password in demo:
            uid = str(uuid.uuid4()); uids[email] = uid
            db.execute("INSERT INTO users VALUES(?,?,?,?,?,?,?,1,?)", (uid,name,email,"+91 90000 00000",hash_password(password),role,dept,now()))
        citizen = uids["citizen@civicfix.demo"]
        samples = [
            ("Water leaking near community park", "A water pipe has been leaking continuously since yesterday, leaving a large puddle along the walkway.", "WATER_SUPPLY", "HIGH", "IN_PROGRESS", "Water Supply Department", "Lakeview Road, Ward 4"),
            ("Pothole on the main road", "A deep pothole near the bus stop is forcing cyclists into traffic and has damaged several vehicles.", "ROAD_DAMAGE", "HIGH", "ASSIGNED", "Roads & Infrastructure", "Market Street, Ward 2"),
            ("Missed waste collection", "The bins on our lane have not been collected for three days and rubbish is spilling onto the footpath.", "WASTE_MANAGEMENT", "MEDIUM", "UNDER_REVIEW", "Sanitation Department", "Neem Lane, Ward 7"),
            ("Blocked storm drain", "The drain is blocked with leaves and water is pooling near the school entrance after rain.", "DRAINAGE", "HIGH", "RESOLVED", "Drainage Department", "School Road, Ward 3"),
            ("Streetlight out near crossing", "The streetlight at the pedestrian crossing has been off for a week and the area is very dark at night.", "STREETLIGHT", "MEDIUM", "CLOSED", "Electrical & Streetlights", "Garden Avenue, Ward 1"),
            ("Fallen branch in public park", "A large branch has fallen across the walking path and is blocking access to the playground.", "PARKS", "LOW", "IN_PROGRESS", "Parks & Horticulture", "Central Park, Ward 5"),
            ("Water supply interruption", "Several homes have had no water since early this morning. Please check the local supply line.", "WATER_SUPPLY", "HIGH", "UNDER_REVIEW", "Water Supply Department", "Hillview Colony, Ward 8"),
            ("Overflowing public bin", "The public bin beside the market is full and attracting stray animals. It needs prompt collection.", "SANITATION", "MEDIUM", "ASSIGNED", "Sanitation Department", "Old Market, Ward 2"),
            ("Cracked footpath", "A section of footpath has broken up and creates a trip hazard for older residents.", "ROAD_DAMAGE", "LOW", "CLOSED", "Roads & Infrastructure", "Temple Street, Ward 6"),
            ("Water pipe burst", "A major pipe has burst and water is flooding the intersection. Traffic is becoming unsafe.", "WATER_SUPPLY", "CRITICAL", "IN_PROGRESS", "Water Supply Department", "Station Junction, Ward 1"),
        ]
        for i,(title,desc,cat,pri,status,dept,address) in enumerate(samples):
            did = dep[dept]; cid=str(uuid.uuid4()); created=(datetime.now(timezone.utc)-timedelta(days=i+1)).isoformat(timespec="seconds")
            num=f"CF-2026-{i+1:04d}"; due=(datetime.fromisoformat(created)+timedelta(hours=SLA_HOURS[pri])).isoformat(timespec="seconds")
            db.execute("INSERT INTO complaints(id,complaint_number,citizen_id,title,description,category,ai_category,priority,ai_priority,status,department_id,location_address,ai_confidence,ai_explanation,risk_flags,sla_due_at,resolved_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (cid,num,citizen,title,desc,cat,cat,pri,pri,status,did,address,.91,"Keyword-based demo analysis; staff review required.","[]",due,now() if status=="CLOSED" else None,created,created))
            db.execute("INSERT INTO activities VALUES(?,?,?,?,?,?,?)", (str(uuid.uuid4()),cid,citizen,"SUBMITTED","Complaint submitted by citizen.","PUBLIC",created))
            if status in ("ASSIGNED","IN_PROGRESS","RESOLVED","CLOSED"):
                db.execute("INSERT INTO activities VALUES(?,?,?,?,?,?,?)", (str(uuid.uuid4()),cid,uids["admin@civicfix.demo"],"ASSIGNED",f"Assigned to {dept}.","PUBLIC",created))
    db.commit(); db.close()

def hash_password(password):
    salt=secrets.token_bytes(16)
    return salt.hex()+":"+hashlib.pbkdf2_hmac("sha256",password.encode(),salt,210000).hex()

def check_password(password, stored):
    try:
        salt_hex,digest=stored.split(":",1); salt=bytes.fromhex(salt_hex)
        return secrets.compare_digest(hashlib.pbkdf2_hmac("sha256",password.encode(),salt,210000).hex(),digest)
    except Exception: return False

def user_dict(row):
    if not row: return None
    u=dict(row); u.pop("password_hash",None)
    return u

def current_user():
    if hasattr(g,"user"): return g.user
    token=request.headers.get("Authorization","").removeprefix("Bearer ")
    if not token: g.user=None; return None
    db=connect(); row=db.execute("SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token=? AND s.expires_at>? AND u.is_active=1",(token,now())).fetchone(); db.close()
    g.user=user_dict(row); return g.user

def auth(*roles):
    def deco(fn):
        @wraps(fn)
        def wrapped(*args,**kwargs):
            u=current_user()
            if not u: return error("Please sign in to continue.",401)
            if roles and u["role"] not in roles: return error("You do not have permission to do that.",403)
            return fn(*args,**kwargs)
        return wrapped
    return deco

def error(message,status=400,**extra): return jsonify({"ok":False,"error":{"message":message,**extra}}),status
def ok(data=None,status=200,**extra): return jsonify({"ok":True,"data":data,**extra}),status
def audit(db,actor,action,entity,entity_id,details=""):
    db.execute("INSERT INTO audit_logs VALUES(?,?,?,?,?,?,?)",(str(uuid.uuid4()),actor,action,entity,entity_id,details,now()))
def notify(db,uid,cid,title,message):
    if uid: db.execute("INSERT INTO notifications VALUES(?,?,?,?,?,0,?)",(str(uuid.uuid4()),uid,cid,title,message,now()))
def activity(db,cid,actor,kind,description,visibility="PUBLIC"):
    db.execute("INSERT INTO activities VALUES(?,?,?,?,?,?,?)",(str(uuid.uuid4()),cid,actor,kind,description,visibility,now()))

_last_sla_scan = 0.0
@APP.before_request
def monitor_sla():
    """Perform a throttled, idempotent SLA sweep whenever the app receives traffic."""
    global _last_sla_scan
    import time
    if not request.path.startswith("/api/") or time.time()-_last_sla_scan<45: return
    _last_sla_scan=time.time(); db=connect()
    overdue=db.execute("SELECT * FROM complaints WHERE status NOT IN ('CLOSED','REJECTED') AND sla_due_at IS NOT NULL AND sla_due_at<? AND NOT EXISTS (SELECT 1 FROM audit_logs a WHERE a.entity_type='complaint' AND a.entity_id=complaints.id AND a.action='SLA_ESCALATION')",(now(),)).fetchall()
    for c in overdue:
        activity(db,c["id"],None,"SLA_ESCALATION","Demonstration SLA deadline passed; follow-up is required.")
        recipients=set()
        if c["assigned_employee_id"]: recipients.add(c["assigned_employee_id"])
        if c["department_id"]: recipients.update(r[0] for r in db.execute("SELECT id FROM users WHERE department_id=? AND role='DEPARTMENT_HEAD' AND is_active=1",(c["department_id"],)))
        for uid in recipients: notify(db,uid,c["id"],"SLA escalation",f"{c['complaint_number']} is past its demonstration SLA deadline.")
        audit(db,None,"SLA_ESCALATION","complaint",c["id"],c["sla_due_at"])
    db.commit(); db.close()

def classify(title, description, provided=None):
    text=(title+" "+description).lower()
    rules={"WATER_SUPPLY":["water","leak","pipe","pipeline","supply"],"ROAD_DAMAGE":["pothole","road","footpath","pavement","crack"],"WASTE_MANAGEMENT":["waste","rubbish","garbage","collection","bin"],"DRAINAGE":["drain","flood","flooding","sewer","waterlogging"],"STREETLIGHT":["streetlight","street light","lamp","electrical","light out"],"SANITATION":["sanitation","dirty","overflowing","smell"],"PUBLIC_HEALTH":["health","mosquito","contamination","disease"],"PARKS":["park","tree","branch","playground","garden"]}
    scores={k:sum(text.count(w) for w in words) for k,words in rules.items()}; category=max(scores,key=scores.get) if max(scores.values(),default=0)>0 else (provided if provided in CATEGORIES else "OTHER")
    confidence=min(.95,.67+.08*scores.get(category,0)) if scores.get(category,0) else .45
    flags=[]
    if any(w in text for w in ["unsafe","injury","danger","burst","flooding","electrocution","collapsed","fire"]): flags.append("POTENTIAL_SAFETY_RISK")
    if flags: priority="CRITICAL"
    elif any(w in text for w in ["major","continuous","urgent","traffic","burst","overflow"]): priority="HIGH"
    elif category in ("ROAD_DAMAGE","WATER_SUPPLY","DRAINAGE"): priority="MEDIUM"
    else: priority="LOW"
    return {"predicted_category":category,"recommended_department":None,"recommended_priority":priority,"confidence":round(confidence,2),"explanation":"Deterministic demo classifier matched issue keywords. A staff member must confirm classification and priority.","risk_flags":flags,"provider":"keyword-fallback"}

def recommend_department(db,category):
    rows=db.execute("SELECT d.id,d.name,d.categories,(SELECT COUNT(*) FROM complaints c WHERE c.department_id=d.id AND c.status NOT IN ('CLOSED','REJECTED')) workload FROM departments d WHERE d.is_active=1 ORDER BY workload,d.name").fetchall()
    return next((row for row in rows if category in (row["categories"] or "").split(",")),None)

def full_complaint(db,row,include_private=False):
    c=dict(row); c["attachments"]=json.loads(c.get("attachments") or "[]"); c["risk_flags"]=json.loads(c.get("risk_flags") or "[]")
    d=db.execute("SELECT name FROM departments WHERE id=?",(c["department_id"],)).fetchone(); c["department_name"]=d["name"] if d else None
    u=db.execute("SELECT full_name FROM users WHERE id=?",(c["assigned_employee_id"],)).fetchone(); c["assigned_employee_name"]=u["full_name"] if u else None
    c["activities"]=[dict(a) for a in db.execute("SELECT a.id,a.activity_type,a.description,a.visibility,a.created_at,u.full_name AS actor_name FROM activities a LEFT JOIN users u ON u.id=a.actor_id WHERE a.complaint_id=? AND (? OR a.visibility='PUBLIC') ORDER BY a.created_at",(c["id"],int(include_private)))]
    return c

@APP.get("/")
def home(): return send_from_directory(ROOT/"static","index.html")

@APP.get("/uploads/<path:name>")
def uploaded(name): return send_from_directory(UPLOAD_DIR,name,as_attachment=False)

@APP.get("/api/health")
def health(): return ok({"status":"healthy","ai":"deterministic-fallback","database":"sqlite","time":now()})

@APP.post("/api/auth/login")
def login():
    data=request.get_json(silent=True) or {}; email=(data.get("email") or "").strip().lower(); password=data.get("password") or ""
    db=connect(); row=db.execute("SELECT * FROM users WHERE email=? AND is_active=1",(email,)).fetchone()
    if not row or not check_password(password,row["password_hash"]): db.close(); return error("Email or password is incorrect.",401)
    token=secrets.token_urlsafe(36); db.execute("INSERT INTO sessions VALUES(?,?,?)",(token,row["id"],(datetime.now(timezone.utc)+timedelta(hours=12)).isoformat(timespec="seconds"))); db.commit(); db.close()
    return ok({"token":token,"user":user_dict(row)})

@APP.post("/api/auth/register")
def register():
    d=request.get_json(silent=True) or {}; name=(d.get("full_name") or "").strip(); email=(d.get("email") or "").strip().lower(); password=d.get("password") or ""; phone=(d.get("phone") or "").strip()
    if len(name)<2 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+",email) or len(password)<8: return error("Enter your name, a valid email, and a password of at least 8 characters.")
    db=connect(); uid=str(uuid.uuid4())
    try: db.execute("INSERT INTO users VALUES(?,?,?,?,?,'CITIZEN',NULL,1,?)",(uid,name,email,phone,hash_password(password),now())); db.commit()
    except sqlite3.IntegrityError: db.close(); return error("An account with that email already exists.",409)
    db.close(); return login_with(email,password)

def login_with(email,password):
    db=connect(); row=db.execute("SELECT * FROM users WHERE email=?",(email,)).fetchone(); token=secrets.token_urlsafe(36); db.execute("INSERT INTO sessions VALUES(?,?,?)",(token,row["id"],(datetime.now(timezone.utc)+timedelta(hours=12)).isoformat(timespec="seconds"))); db.commit(); db.close(); return ok({"token":token,"user":user_dict(row)},201)

@APP.post("/api/auth/logout")
@auth()
def logout():
    token=request.headers.get("Authorization","").removeprefix("Bearer "); db=connect(); db.execute("DELETE FROM sessions WHERE token=?",(token,)); db.commit(); db.close(); return ok({"logged_out":True})

@APP.get("/api/auth/me")
@auth()
def me(): return ok(current_user())

@APP.get("/api/departments")
@auth()
def departments():
    db=connect(); rows=[dict(r) for r in db.execute("SELECT * FROM departments WHERE is_active=1 ORDER BY name")]; db.close()
    for r in rows: r["categories"]=r["categories"].split(",")
    return ok(rows)

@APP.get("/api/users")
@auth("ADMIN","SYSTEM_ADMIN","DEPARTMENT_HEAD")
def users():
    u=current_user(); db=connect(); where=""; params=[]
    if u["role"]=="DEPARTMENT_HEAD": where=" WHERE department_id=? AND role IN ('EMPLOYEE','DEPARTMENT_HEAD') AND is_active=1"; params.append(u["department_id"])
    rows=[dict(r) for r in db.execute("SELECT id,full_name,email,role,department_id,is_active FROM users"+where+" ORDER BY full_name",params)]; db.close(); return ok(rows)

@APP.post("/api/users")
@auth("ADMIN","SYSTEM_ADMIN")
def create_user():
    d=request.get_json(silent=True) or {}; name=(d.get("full_name") or "").strip(); email=(d.get("email") or "").strip().lower(); password=d.get("password") or ""; role=d.get("role") or ""; did=d.get("department_id") or None
    if len(name)<2 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+",email) or len(password)<8: return error("Enter a name, valid email, and password of at least 8 characters.")
    if role not in ROLES: return error("Choose a valid role.")
    if role in ("EMPLOYEE","DEPARTMENT_HEAD") and not did: return error("Employees and department heads need a department.")
    db=connect(); uid=str(uuid.uuid4())
    try: db.execute("INSERT INTO users VALUES(?,?,?,?,?,?,?,?,?)",(uid,name,email,(d.get("phone") or "").strip(),hash_password(password),role,did,1,now()))
    except sqlite3.IntegrityError: db.close(); return error("That email is already registered, or the department is invalid.",409)
    audit(db,current_user()["id"],"USER_CREATED","user",uid,role); db.commit(); db.close(); return ok({"id":uid,"full_name":name,"email":email,"role":role,"department_id":did},201)

@APP.patch("/api/users/<uid>")
@auth("ADMIN","SYSTEM_ADMIN")
def update_user(uid):
    d=request.get_json(silent=True) or {}; db=connect(); row=db.execute("SELECT * FROM users WHERE id=?",(uid,)).fetchone()
    if not row: db.close(); return error("User not found.",404)
    if row["id"]==current_user()["id"] and d.get("is_active") is False: db.close(); return error("You cannot deactivate your own account.",409)
    next_role=d.get("role",row["role"]); next_department=d.get("department_id",row["department_id"])
    if next_role in ("EMPLOYEE","DEPARTMENT_HEAD") and not next_department: db.close(); return error("Employees and department heads need a department.")
    updates=[]; vals=[]
    if "role" in d:
        if d["role"] not in ROLES: db.close(); return error("Choose a valid role.")
        updates.append("role=?"); vals.append(d["role"])
    if "department_id" in d:
        did=d["department_id"] or None
        if did and not db.execute("SELECT 1 FROM departments WHERE id=?",(did,)).fetchone(): db.close(); return error("Department not found.")
        updates.append("department_id=?"); vals.append(did)
    if "is_active" in d: updates.append("is_active=?"); vals.append(int(bool(d["is_active"])))
    if "password" in d:
        if len(d["password"])<8: db.close(); return error("Password must be at least 8 characters.")
        updates.append("password_hash=?"); vals.append(hash_password(d["password"]))
    if not updates: db.close(); return error("No supported changes provided.")
    vals.append(uid); db.execute("UPDATE users SET "+",".join(updates)+" WHERE id=?",vals); audit(db,current_user()["id"],"USER_UPDATED","user",uid,json.dumps({k:v for k,v in d.items() if k!="password"})); db.commit(); db.close(); return ok({"updated":True})

@APP.post("/api/departments")
@auth("ADMIN","SYSTEM_ADMIN")
def create_department():
    d=request.get_json(silent=True) or {}; name=(d.get("name") or "").strip(); cats=d.get("categories") or []
    if len(name)<3: return error("Department name must be at least 3 characters.")
    db=connect(); did=str(uuid.uuid4())
    try: db.execute("INSERT INTO departments VALUES(?,?,?,?,1,?)",(did,name,d.get("description",""),",".join(c for c in cats if c in CATEGORIES),now())); db.commit()
    except sqlite3.IntegrityError: db.close(); return error("That department already exists.",409)
    audit(db,current_user()["id"],"DEPARTMENT_CREATED","department",did,name); db.commit(); db.close(); return ok({"id":did,"name":name},201)

@APP.get("/api/complaints")
@auth()
def list_complaints():
    u=current_user(); page=max(1,request.args.get("page",1,type=int)); limit=min(100,max(1,request.args.get("limit",50,type=int))); clauses=[]; params=[]
    if u["role"]=="CITIZEN": clauses.append("c.citizen_id=?"); params.append(u["id"])
    elif u["role"] in ("EMPLOYEE","DEPARTMENT_HEAD"):
        clauses.append("(c.department_id=? OR (c.department_id IS NULL AND c.ai_department=(SELECT name FROM departments WHERE id=?)))"); params.extend([u["department_id"],u["department_id"]])
    for field in ("status","priority","category","department_id"):
        val=request.args.get(field)
        if val: clauses.append(f"c.{field}=?"); params.append(val)
    q=(request.args.get("q") or "").strip()
    if q: clauses.append("(c.title LIKE ? OR c.description LIKE ? OR c.complaint_number LIKE ? OR c.location_address LIKE ?)"); params.extend([f"%{q}%"]*4)
    where=" WHERE "+" AND ".join(clauses) if clauses else ""; db=connect(); total=db.execute("SELECT COUNT(*) FROM complaints c"+where,params).fetchone()[0]
    rows=db.execute("SELECT c.*,d.name AS department_name FROM complaints c LEFT JOIN departments d ON d.id=c.department_id"+where+" ORDER BY c.created_at DESC LIMIT ? OFFSET ?",params+[limit,(page-1)*limit]).fetchall()
    output=[full_complaint(db,r,u["role"]!="CITIZEN") for r in rows]; db.close()
    return ok(output,pagination={"page":page,"limit":limit,"total":total,"pages":(total+limit-1)//limit})

@APP.post("/api/complaints")
@auth()
def create_complaint():
    u=current_user()
    if u["role"] not in ("CITIZEN","ADMIN","SYSTEM_ADMIN"): return error("Only citizens and administrators can submit complaints.",403)
    data=request.form.to_dict() if request.mimetype=="multipart/form-data" else (request.get_json(silent=True) or {})
    title=(data.get("title") or "").strip(); desc=(data.get("description") or "").strip(); address=(data.get("location_address") or "").strip(); contact=(data.get("contact_phone") or u.get("phone") or "").strip(); provided=data.get("category") or ""
    if not 5<=len(title)<=150: return error("Title must be between 5 and 150 characters.")
    if not 20<=len(desc)<=3000: return error("Description must be between 20 and 3000 characters.")
    if not address or not contact or not re.fullmatch(r"[+\d][\d ()-]{6,18}",contact): return error("Provide a location and a valid contact phone number.")
    if provided and provided not in CATEGORIES: return error("Choose a valid complaint category.")
    files=[]
    for f in request.files.getlist("attachments"):
        if not f.filename: continue
        ext=Path(f.filename).suffix.lower()
        if ext not in (".jpg",".jpeg",".png",".webp"): return error("Attachments must be JPG, PNG, or WebP images.")
        name=secrets.token_hex(12)+ext; f.save(UPLOAD_DIR/name); files.append({"name":secure_filename(f.filename),"url":"/uploads/"+name})
    result=classify(title,desc,provided); cat=result["predicted_category"]; priority=result["recommended_priority"]
    db=connect(); didrow=recommend_department(db,cat); did=didrow["id"] if didrow else None; result["recommended_department"]=didrow["name"] if didrow else None
    cid=str(uuid.uuid4()); count=db.execute("SELECT COUNT(*) FROM complaints").fetchone()[0]+1; num=f"CF-{datetime.now().year}-{count:04d}"
    due=(datetime.now(timezone.utc)+timedelta(hours=SLA_HOURS[priority])).isoformat(timespec="seconds")
    status="UNDER_REVIEW"; confidence=result["confidence"] if result else None
    db.execute("INSERT INTO complaints(id,complaint_number,citizen_id,title,description,category,ai_category,priority,ai_priority,status,department_id,ai_department,location_address,latitude,longitude,ai_confidence,ai_explanation,risk_flags,sla_due_at,created_at,updated_at,attachments) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",(cid,num,u["id"],title,desc,cat,cat,priority,priority,status,None,result["recommended_department"],address,parse_float(data.get("latitude")),parse_float(data.get("longitude")),confidence,result["explanation"],json.dumps(result["risk_flags"]),due,now(),now(),json.dumps(files)))
    activity(db,cid,u["id"],"SUBMITTED","Complaint submitted. Keyword based recommendations are pending staff review.")
    for admin in db.execute("SELECT id FROM users WHERE role IN ('ADMIN','SYSTEM_ADMIN')"): notify(db,admin["id"],cid,"New complaint received",f"{num}: {title}")
    if didrow:
        for head in db.execute("SELECT id FROM users WHERE department_id=? AND role='DEPARTMENT_HEAD' AND is_active=1",(didrow["id"],)):
            notify(db,head["id"],cid,"Complaint suggested for your department",f"{num} matches {didrow['name']}. Review it; it is not assigned yet.")
    audit(db,u["id"],"COMPLAINT_CREATED","complaint",cid,num); db.commit(); row=db.execute("SELECT * FROM complaints WHERE id=?",(cid,)).fetchone(); out=full_complaint(db,row); db.close()
    return ok(out,201,analysis=result)

def parse_float(v):
    try:
        f=float(v); return f if -180<=f<=180 else None
    except (TypeError,ValueError): return None

def get_complaint(db,cid): return db.execute("SELECT * FROM complaints WHERE id=?",(cid,)).fetchone()
def can_view(u,c):
    if u["role"] in ("ADMIN","SYSTEM_ADMIN") or (u["role"]=="CITIZEN" and c["citizen_id"]==u["id"]): return True
    if u["role"] in ("EMPLOYEE","DEPARTMENT_HEAD"):
        if c["department_id"]==u["department_id"]: return True
        if not c["department_id"] and c["ai_department"] and u.get("department_id"):
            db=connect(); department=db.execute("SELECT name FROM departments WHERE id=?",(u["department_id"],)).fetchone(); db.close()
            return bool(department and department["name"]==c["ai_department"])
    return False

@APP.get("/api/complaints/<cid>")
@auth()
def complaint_detail(cid):
    db=connect(); c=get_complaint(db,cid)
    if not c: db.close(); return error("Complaint not found.",404)
    if not can_view(current_user(),c): db.close(); return error("You cannot access this complaint.",403)
    out=full_complaint(db,c,current_user()["role"]!="CITIZEN"); db.close(); return ok(out)

@APP.post("/api/complaints/<cid>/analyze")
@auth("ADMIN","SYSTEM_ADMIN","DEPARTMENT_HEAD")
def analyze_complaint(cid):
    db=connect(); c=get_complaint(db,cid)
    if not c: db.close(); return error("Complaint not found.",404)
    if current_user()["role"]=="DEPARTMENT_HEAD" and not can_view(current_user(),c): db.close(); return error("You cannot analyze another department's complaint.",403)
    result=classify(c["title"],c["description"],c["category"]); dept=recommend_department(db,result["predicted_category"])
    result["recommended_department"]=dept["name"] if dept else None
    db.execute("UPDATE complaints SET ai_category=?,ai_priority=?,ai_department=?,ai_confidence=?,ai_explanation=?,risk_flags=?,updated_at=? WHERE id=?",(result["predicted_category"],result["recommended_priority"],result["recommended_department"],result["confidence"],result["explanation"],json.dumps(result["risk_flags"]),now(),cid)); activity(db,cid,current_user()["id"],"AI_ANALYZED","Complaint re-analyzed using deterministic fallback.","INTERNAL"); db.commit(); db.close(); return ok(result)

@APP.patch("/api/complaints/<cid>")
@auth("ADMIN","SYSTEM_ADMIN","DEPARTMENT_HEAD")
def edit_complaint(cid):
    d=request.get_json(silent=True) or {}; db=connect(); c=get_complaint(db,cid)
    if not c: db.close(); return error("Complaint not found.",404)
    if current_user()["role"]=="DEPARTMENT_HEAD" and not can_view(current_user(),c): db.close(); return error("You cannot edit another department's complaint.",403)
    updates=[]; values=[]
    for field,allowed in (("category",CATEGORIES),("priority",PRIORITIES)):
        if field in d:
            if d[field] not in allowed: db.close(); return error(f"Invalid {field}.")
            updates.append(field+"=?"); values.append(d[field])
    if "category" in d: updates.append("ai_category=ai_category")
    if not updates: db.close(); return error("No editable fields provided.")
    updates.append("updated_at=?"); values.extend([now(),cid]); db.execute("UPDATE complaints SET "+",".join(updates)+" WHERE id=?",values)
    activity(db,cid,current_user()["id"],"CLASSIFICATION_UPDATED","Staff updated complaint classification or priority.","INTERNAL"); audit(db,current_user()["id"],"COMPLAINT_EDITED","complaint",cid,json.dumps(d)); db.commit(); db.close(); return ok({"updated":True})

@APP.post("/api/complaints/<cid>/assign")
@auth("ADMIN","SYSTEM_ADMIN","DEPARTMENT_HEAD")
def assign(cid):
    d=request.get_json(silent=True) or {}; db=connect(); c=get_complaint(db,cid)
    if not c: db.close(); return error("Complaint not found.",404)
    u=current_user(); did=d.get("department_id") or c["department_id"]; employee=d.get("assigned_employee_id")
    if u["role"]=="DEPARTMENT_HEAD" and did!=u["department_id"]: db.close(); return error("Department heads can only manage their own department.",403)
    dept=db.execute("SELECT * FROM departments WHERE id=? AND is_active=1",(did,)).fetchone() if did else None
    if not dept: db.close(); return error("Choose an active department.")
    if employee:
        emp=db.execute("SELECT * FROM users WHERE id=? AND role='EMPLOYEE' AND department_id=? AND is_active=1",(employee,did)).fetchone()
        if not emp: db.close(); return error("The selected employee is not active in that department.")
    reason=(d.get("reason") or "Initial assignment").strip()
    if c["department_id"] and c["department_id"]!=did and len(reason)<5: db.close(); return error("A reason is required when reassigning.")
    priority=d.get("priority",c["priority"])
    if priority not in PRIORITIES: db.close(); return error("Choose a valid priority.")
    due=(datetime.now(timezone.utc)+timedelta(hours=SLA_HOURS[priority])).isoformat(timespec="seconds")
    db.execute("UPDATE complaints SET department_id=?,assigned_employee_id=?,priority=?,status='ASSIGNED',sla_due_at=?,updated_at=? WHERE id=?",(did,employee,priority,due,now(),cid))
    activity(db,cid,u["id"],"ASSIGNED",f"Assigned to {dept['name']}"+(f" and {emp['full_name']}" if employee else "")+f". Reason: {reason}")
    for member in db.execute("SELECT id FROM users WHERE department_id=? AND role IN ('EMPLOYEE','DEPARTMENT_HEAD')",(did,)): notify(db,member["id"],cid,"Complaint assigned",f"{c['complaint_number']} has been assigned to {dept['name']}.")
    if c["citizen_id"]: notify(db,c["citizen_id"],cid,"Complaint assigned",f"Your complaint {c['complaint_number']} is with {dept['name']}.")
    db.execute("INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?,?,NULL)",(str(uuid.uuid4()),cid,did,employee,c["title"],c["description"],"PENDING",due,now()))
    audit(db,u["id"],"COMPLAINT_ASSIGNED","complaint",cid,reason); db.commit(); db.close(); return ok({"assigned":True,"sla_due_at":due})

@APP.post("/api/complaints/<cid>/status")
@auth("EMPLOYEE","DEPARTMENT_HEAD","ADMIN","SYSTEM_ADMIN","CITIZEN")
def status_change(cid):
    d=request.get_json(silent=True) or {}; new=d.get("status"); reason=(d.get("reason") or "").strip(); u=current_user(); db=connect(); c=get_complaint(db,cid)
    if not c: db.close(); return error("Complaint not found.",404)
    if not can_view(u,c): db.close(); return error("You cannot access this complaint.",403)
    if u["role"]=="CITIZEN" and new!="REOPENED": db.close(); return error("Citizens can only reopen a closed complaint.",403)
    if u["role"]=="EMPLOYEE" and new not in ("IN_PROGRESS","ON_HOLD","RESOLVED"): db.close(); return error("Employees can update work progress and submit resolutions only.",403)
    transitions={"SUBMITTED":["UNDER_REVIEW","REJECTED"],"UNDER_REVIEW":["ASSIGNED","REJECTED"],"ASSIGNED":["IN_PROGRESS","ON_HOLD"],"IN_PROGRESS":["ON_HOLD","RESOLVED"],"ON_HOLD":["IN_PROGRESS","REJECTED"],"RESOLVED":["CLOSED","IN_PROGRESS"],"CLOSED":["REOPENED"],"REOPENED":["UNDER_REVIEW","ASSIGNED"]}
    if new not in transitions.get(c["status"],[]): db.close(); return error(f"Cannot move a complaint from {c['status']} to {new}.",409)
    if new in ("CLOSED","IN_PROGRESS") and c["status"]=="RESOLVED" and u["role"] not in ("DEPARTMENT_HEAD","ADMIN","SYSTEM_ADMIN"): db.close(); return error("Only a department head or administrator can review a resolution.",403)
    if new=="REOPENED" and u["role"] not in ("CITIZEN","ADMIN","SYSTEM_ADMIN"): db.close(); return error("Only the citizen or an administrator can reopen a closed complaint.",403)
    if new=="RESOLVED" and not (d.get("resolution") or c["resolution"]): db.close(); return error("Add resolution notes before submitting for review.")
    if new in ("ON_HOLD","REJECTED") and len(reason)<5: db.close(); return error("Add a reason for this status change.")
    if new=="REJECTED" and u["role"] not in ("DEPARTMENT_HEAD","ADMIN","SYSTEM_ADMIN"): db.close(); return error("Only a department head or administrator can reject a complaint.",403)
    resolution=(d.get("resolution") or c["resolution"])
    resolved=now() if new=="RESOLVED" else c["resolved_at"]
    db.execute("UPDATE complaints SET status=?,resolution=?,resolved_at=?,updated_at=? WHERE id=?",(new,resolution,resolved,now(),cid))
    activity(db,cid,u["id"],new,reason or ("Resolution submitted for verification." if new=="RESOLVED" else f"Status changed to {new.replace('_',' ').lower()}."))
    recipients={c["citizen_id"]}
    if c["department_id"]:
        recipients.update(r[0] for r in db.execute("SELECT id FROM users WHERE department_id=? AND role='DEPARTMENT_HEAD'",(c["department_id"],)))
    for rid in recipients: notify(db,rid,cid,"Complaint update",f"{c['complaint_number']} is now {new.replace('_',' ').lower()}.")
    audit(db,u["id"],"STATUS_CHANGED","complaint",cid,new); db.commit(); db.close(); return ok({"status":new})

@APP.post("/api/complaints/<cid>/comments")
@auth()
def add_comment(cid):
    d=request.get_json(silent=True) or {}; body=(d.get("comment") or "").strip(); u=current_user(); db=connect(); c=get_complaint(db,cid)
    if not c: db.close(); return error("Complaint not found.",404)
    if not can_view(u,c): db.close(); return error("You cannot access this complaint.",403)
    if not 2<=len(body)<=2000: db.close(); return error("Comment must be between 2 and 2000 characters.")
    internal=bool(d.get("internal"))
    if internal and u["role"]=="CITIZEN": db.close(); return error("Citizens cannot add internal notes.",403)
    activity(db,cid,u["id"],"COMMENT",body,"INTERNAL" if internal else "PUBLIC")
    if not internal: notify(db,c["citizen_id"],cid,"New complaint comment",f"There is an update on {c['complaint_number']}.")
    db.commit(); db.close(); return ok({"added":True},201)

@APP.post("/api/complaints/<cid>/evidence")
@auth("EMPLOYEE","DEPARTMENT_HEAD","ADMIN","SYSTEM_ADMIN")
def evidence(cid):
    u=current_user(); db=connect(); c=get_complaint(db,cid)
    if not c: db.close(); return error("Complaint not found.",404)
    if not can_view(u,c): db.close(); return error("You cannot access this complaint.",403)
    files=json.loads(c["attachments"] or "[]")
    for f in request.files.getlist("evidence"):
        ext=Path(f.filename).suffix.lower()
        if ext not in (".jpg",".jpeg",".png",".webp",".pdf"): db.close(); return error("Evidence must be JPG, PNG, WebP, or PDF.")
        name=secrets.token_hex(12)+ext; f.save(UPLOAD_DIR/name); files.append({"name":secure_filename(f.filename),"url":"/uploads/"+name,"evidence":True})
    db.execute("UPDATE complaints SET attachments=?,updated_at=? WHERE id=?",(json.dumps(files),now(),cid)); activity(db,cid,u["id"],"EVIDENCE_ADDED","Resolution evidence uploaded."); db.commit(); db.close(); return ok({"uploaded":True})

@APP.get("/api/tasks")
@auth("EMPLOYEE","DEPARTMENT_HEAD","ADMIN","SYSTEM_ADMIN")
def tasks():
    u=current_user(); db=connect(); where=""; p=[]
    if u["role"] in ("EMPLOYEE","DEPARTMENT_HEAD"): where=" WHERE t.department_id=?"; p=[u["department_id"]]
    rows=[dict(r) for r in db.execute("SELECT t.*,c.complaint_number,d.name department_name,u.full_name assigned_name FROM tasks t LEFT JOIN complaints c ON c.id=t.complaint_id LEFT JOIN departments d ON d.id=t.department_id LEFT JOIN users u ON u.id=t.assigned_to"+where+" ORDER BY t.created_at DESC",p)]; db.close(); return ok(rows)

@APP.post("/api/tasks")
@auth("DEPARTMENT_HEAD","ADMIN","SYSTEM_ADMIN")
def create_task():
    d=request.get_json(silent=True) or {}; u=current_user(); db=connect(); c=get_complaint(db,d.get("complaint_id",""))
    if not c: db.close(); return error("Complaint not found.",404)
    if u["role"]=="DEPARTMENT_HEAD" and c["department_id"]!=u["department_id"]: db.close(); return error("You can only create tasks in your department.",403)
    tid=str(uuid.uuid4()); db.execute("INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?,?,NULL)",(tid,c["id"],c["department_id"],d.get("assigned_to"),d.get("title",c["title"]),d.get("description",""),"PENDING",c["sla_due_at"],now())); db.commit(); db.close(); return ok({"id":tid},201)

@APP.patch("/api/tasks/<tid>")
@auth("EMPLOYEE","DEPARTMENT_HEAD","ADMIN","SYSTEM_ADMIN")
def update_task(tid):
    d=request.get_json(silent=True) or {}; status=d.get("status")
    if status not in ("PENDING","ACCEPTED","IN_PROGRESS","COMPLETED","CANCELLED"): return error("Invalid task status.")
    db=connect(); t=db.execute("SELECT * FROM tasks WHERE id=?",(tid,)).fetchone()
    if not t: db.close(); return error("Task not found.",404)
    u=current_user()
    if u["role"] in ("EMPLOYEE","DEPARTMENT_HEAD") and t["department_id"]!=u["department_id"]: db.close(); return error("You cannot update this task.",403)
    db.execute("UPDATE tasks SET status=?,assigned_to=COALESCE(?,assigned_to),completed_at=? WHERE id=?",(status,d.get("assigned_to"),now() if status=="COMPLETED" else None,tid)); db.commit(); db.close(); return ok({"status":status})

@APP.get("/api/dashboard/summary")
@auth()
def summary():
    u=current_user(); clauses=[]; params=[]
    if u["role"]=="CITIZEN": clauses.append("citizen_id=?"); params.append(u["id"])
    elif u["role"] in ("EMPLOYEE","DEPARTMENT_HEAD"): clauses.append("department_id=?"); params.append(u["department_id"])
    where=" WHERE "+" AND ".join(clauses) if clauses else ""; db=connect(); total=db.execute("SELECT COUNT(*) FROM complaints"+where,params).fetchone()[0]
    rows=db.execute("SELECT status,priority,sla_due_at,resolved_at FROM complaints"+where,params).fetchall(); pending=sum(r["status"] not in ("CLOSED","REJECTED") for r in rows); resolved=sum(r["status"] in ("CLOSED","RESOLVED") for r in rows); overdue=sum(r["status"] not in ("CLOSED","REJECTED") and r["sla_due_at"] and r["sla_due_at"]<now() for r in rows)
    by_status={k:sum(r["status"]==k for r in rows) for k in STATUSES}; by_priority={k:sum(r["priority"]==k for r in rows) for k in PRIORITIES}
    depts=[]
    if u["role"] in ("ADMIN","SYSTEM_ADMIN"):
        depts=[dict(r) for r in db.execute("SELECT d.id,d.name,COUNT(c.id) total,SUM(CASE WHEN c.status NOT IN ('CLOSED','REJECTED') THEN 1 ELSE 0 END) pending FROM departments d LEFT JOIN complaints c ON c.department_id=d.id GROUP BY d.id ORDER BY total DESC")]
    db.close(); return ok({"total":total,"pending":pending,"resolved":resolved,"overdue":overdue,"resolution_rate":round(100*sum(r["status"]=="CLOSED" for r in rows)/total,1) if total else 0,"by_status":by_status,"by_priority":by_priority,"departments":depts})

@APP.get("/api/dashboard/analytics")
@auth("ADMIN","SYSTEM_ADMIN","DEPARTMENT_HEAD")
def analytics():
    u=current_user(); db=connect(); where=""; params=[]
    if u["role"]=="DEPARTMENT_HEAD": where=" WHERE c.department_id=?"; params=[u["department_id"]]
    depts=[dict(r) for r in db.execute("SELECT d.name,COUNT(c.id) total,SUM(CASE WHEN c.status='CLOSED' THEN 1 ELSE 0 END) closed FROM departments d LEFT JOIN complaints c ON c.department_id=d.id"+(" AND c.department_id=?" if where else "")+" GROUP BY d.id ORDER BY total DESC",params)]
    trend=[dict(r) for r in db.execute("SELECT substr(created_at,1,10) day,COUNT(*) count FROM complaints c"+where+" GROUP BY day ORDER BY day DESC LIMIT 14",params)]
    rows=db.execute("SELECT status,priority,sla_due_at,resolved_at FROM complaints c"+where,params).fetchall(); db.close()
    closed=[r for r in rows if r["status"]=="CLOSED" and r["sla_due_at"] and r["resolved_at"]]
    return ok({"departments":depts,"trend":list(reversed(trend)),"sla_compliance":round(100*sum(r["resolved_at"]<=r["sla_due_at"] for r in closed)/len(closed),1) if closed else 0})

@APP.get("/api/insights")
@auth("ADMIN","SYSTEM_ADMIN","DEPARTMENT_HEAD")
def insights():
    s=summary()[0].json["data"]; insights=[]
    high=s["by_priority"].get("HIGH",0)+s["by_priority"].get("CRITICAL",0)
    if high: insights.append({"title":"Urgent cases need attention","text":f"{high} high or critical complaints are in the current view. Review them before standard-priority work.","metric":high,"basis":"Current complaint records"})
    if s["overdue"]: insights.append({"title":"SLA follow-up required","text":f"{s['overdue']} open complaints have passed their demonstration SLA deadline.","metric":s["overdue"],"basis":"Current complaint records and configured demo SLAs"})
    if not insights: insights.append({"title":"Operations are on track","text":"No overdue complaints or immediate high-priority clusters were found in this view.","metric":0,"basis":"Current complaint records"})
    insights.append({"title":"Priority mix","text":f"{s['by_priority'].get('MEDIUM',0)} medium and {s['by_priority'].get('LOW',0)} low priority items are recorded.","metric":s["total"],"basis":"Current complaint records; deterministic summary"})
    return ok({"period":"All available records","insights":insights,"generated_at":now()})

@APP.get("/api/notifications")
@auth()
def notifications():
    db=connect(); rows=[dict(r) for r in db.execute("SELECT * FROM notifications WHERE user_id=? ORDER BY created_at DESC LIMIT 100",(current_user()["id"],))]; db.close(); return ok(rows)

@APP.post("/api/notifications/<nid>/read")
@auth()
def read_notification(nid):
    db=connect(); db.execute("UPDATE notifications SET is_read=1 WHERE id=? AND user_id=?",(nid,current_user()["id"])); db.commit(); db.close(); return ok({"read":True})

@APP.get("/api/reports")
@auth("ADMIN","SYSTEM_ADMIN","DEPARTMENT_HEAD")
def reports():
    start=request.args.get("from",""); end=request.args.get("to",""); department=request.args.get("department_id",""); u=current_user(); where=[]; params=[]
    if start: where.append("c.created_at>=?"); params.append(start)
    if end: where.append("c.created_at<?"); params.append((end+"T23:59:59") if len(end)==10 else end)
    if department: where.append("c.department_id=?"); params.append(department)
    if u["role"]=="DEPARTMENT_HEAD": where.append("c.department_id=?"); params.append(u["department_id"])
    w=" WHERE "+" AND ".join(where) if where else ""; db=connect(); rows=[dict(r) for r in db.execute("SELECT c.complaint_number,c.title,c.category,c.priority,c.status,c.location_address,c.created_at,c.sla_due_at,d.name department_name FROM complaints c LEFT JOIN departments d ON d.id=c.department_id"+w+" ORDER BY c.created_at DESC",params)]; db.close(); return ok(rows)

@APP.get("/api/reports.csv")
@auth("ADMIN","SYSTEM_ADMIN","DEPARTMENT_HEAD")
def export_csv():
    from io import StringIO
    import csv
    payload=reports()[0].json["data"]; output=StringIO(); fields=list(payload[0].keys()) if payload else ["complaint_number","title","category","priority","status","department_name","location_address","created_at","sla_due_at"]
    writer=csv.DictWriter(output,fieldnames=fields); writer.writeheader(); writer.writerows(payload)
    from flask import Response
    return Response(output.getvalue(),mimetype="text/csv",headers={"Content-Disposition":"attachment; filename=civicfix-report.csv"})

@APP.get("/api/audit-logs")
@auth("ADMIN","SYSTEM_ADMIN")
def audit_logs():
    db=connect(); rows=[dict(r) for r in db.execute("SELECT a.*,u.full_name actor_name FROM audit_logs a LEFT JOIN users u ON u.id=a.actor_id ORDER BY a.created_at DESC LIMIT 200")]; db.close(); return ok(rows)

@APP.post("/api/complaints/<cid>/support")
@auth("EMPLOYEE","DEPARTMENT_HEAD","ADMIN","SYSTEM_ADMIN")
def support(cid):
    d=request.get_json(silent=True) or {}; reason=(d.get("reason") or "").strip(); did=d.get("department_id"); db=connect(); c=get_complaint(db,cid)
    if not c: db.close(); return error("Complaint not found.",404)
    if not did or not db.execute("SELECT 1 FROM departments WHERE id=?",(did,)).fetchone() or len(reason)<10: db.close(); return error("Select a department and provide a clear support reason (at least 10 characters).")
    rid=str(uuid.uuid4()); db.execute("INSERT INTO support_requests VALUES(?,?,?,?,?,'PENDING',?)",(rid,cid,c["department_id"],did,reason,now()));
    for member in db.execute("SELECT id FROM users WHERE department_id=? AND role='DEPARTMENT_HEAD'",(did,)): notify(db,member["id"],cid,"Support requested",f"Help requested for {c['complaint_number']}: {reason}")
    activity(db,cid,current_user()["id"],"SUPPORT_REQUESTED",f"Support requested from another department: {reason}","INTERNAL"); db.commit(); db.close(); return ok({"id":rid},201)

@APP.get("/api/support-requests")
@auth("DEPARTMENT_HEAD","ADMIN","SYSTEM_ADMIN")
def support_requests():
    u=current_user(); db=connect(); where=""; params=[]
    if u["role"]=="DEPARTMENT_HEAD": where=" WHERE s.to_department=?"; params=[u["department_id"]]
    rows=[dict(r) for r in db.execute("SELECT s.*,f.name from_department_name,t.name to_department_name,c.complaint_number,c.title complaint_title FROM support_requests s LEFT JOIN departments f ON f.id=s.from_department LEFT JOIN departments t ON t.id=s.to_department LEFT JOIN complaints c ON c.id=s.complaint_id"+where+" ORDER BY s.created_at DESC",params)]; db.close(); return ok(rows)

@APP.patch("/api/support-requests/<rid>")
@auth("DEPARTMENT_HEAD","ADMIN","SYSTEM_ADMIN")
def decide_support_request(rid):
    d=request.get_json(silent=True) or {}; decision=d.get("status"); u=current_user()
    if decision not in ("ACCEPTED","REJECTED"): return error("Choose accepted or rejected.")
    db=connect(); row=db.execute("SELECT * FROM support_requests WHERE id=?",(rid,)).fetchone()
    if not row: db.close(); return error("Support request not found.",404)
    if u["role"]=="DEPARTMENT_HEAD" and row["to_department"]!=u["department_id"]: db.close(); return error("This request is for another department.",403)
    if row["status"]!="PENDING": db.close(); return error("This support request has already been decided.",409)
    db.execute("UPDATE support_requests SET status=? WHERE id=?",(decision,rid))
    for member in db.execute("SELECT id FROM users WHERE department_id=? AND role='DEPARTMENT_HEAD'",(row["from_department"],)): notify(db,member["id"],row["complaint_id"],"Support request update",f"Your cross-department request was {decision.lower()}.")
    activity(db,row["complaint_id"],u["id"],"SUPPORT_"+decision,f"Supporting department {decision.lower()} the request.","INTERNAL"); audit(db,u["id"],"SUPPORT_"+decision,"support_request",rid); db.commit(); db.close(); return ok({"status":decision})

@APP.post("/api/complaints/<cid>/feedback")
@auth("CITIZEN")
def feedback(cid):
    d=request.get_json(silent=True) or {}; rating=d.get("rating"); comment=(d.get("comment") or "").strip(); db=connect(); c=get_complaint(db,cid); u=current_user()
    if not c: db.close(); return error("Complaint not found.",404)
    if c["citizen_id"]!=u["id"]: db.close(); return error("You cannot review another citizen's complaint.",403)
    if c["status"]!="CLOSED": db.close(); return error("Feedback is available after the complaint is closed.",409)
    if not isinstance(rating,int) or not 1<=rating<=5: db.close(); return error("Choose a rating from 1 to 5.")
    try: db.execute("INSERT INTO feedback VALUES(?,?,?,?,?,?)",(str(uuid.uuid4()),cid,u["id"],rating,comment[:1000],now()))
    except sqlite3.IntegrityError: db.close(); return error("Feedback has already been submitted.",409)
    activity(db,cid,u["id"],"FEEDBACK_RECEIVED",f"Citizen submitted a {rating}-star rating.","INTERNAL"); db.commit(); db.close(); return ok({"submitted":True},201)

@APP.errorhandler(413)
def too_large(_): return error("Upload is too large. Maximum request size is 8 MB.",413)

init_db()
if __name__ == "__main__":
    APP.run(host=os.getenv("HOST","127.0.0.1"),port=int(os.getenv("PORT",os.getenv("APP_PORT","8000"))),debug=os.getenv("APP_ENV","development")=="development")
