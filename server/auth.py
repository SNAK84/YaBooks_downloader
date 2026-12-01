"""Local accounts and persistent opaque sessions; application data is shared."""
import hashlib
import hmac
import secrets
import time
from contextlib import closing
from pathlib import Path
import sqlite3
import re
from uuid import uuid4

ROUNDS = 600_000
SESSION_SECONDS = 7 * 24 * 3600
SETUP_TTL = 900
SETUP_KEY = 'admin_setup_code'
PASSWORD_MIN = 6
PASSWORD_MAX = 128
PASSWORD_SPECIAL = '!@#$%^&*-_'
PASSWORD_DESCRIPTION = '6–128 characters, at least one A–Z, a–z, 0–9 and one of !@#$%^&*-_'


def valid_new_password(password):
    if not isinstance(password, str) or not PASSWORD_MIN <= len(password) <= PASSWORD_MAX:
        return False
    try:
        password.encode('utf-8')
    except UnicodeError:
        return False
    return all(re.search(pattern, password) for pattern in (r'[A-Z]', r'[a-z]', r'[0-9]')) and any(c in PASSWORD_SPECIAL for c in password)



def connect(path):
    return sqlite3.connect(path, timeout=10)


def migrate(db):
    db.execute("CREATE TABLE IF NOT EXISTS admin (id INTEGER PRIMARY KEY CHECK(id=1), salt TEXT NOT NULL, verifier TEXT NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS sessions (digest TEXT PRIMARY KEY, expires INTEGER NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS login_limit (id INTEGER PRIMARY KEY CHECK(id=1), count INTEGER NOT NULL, until INTEGER NOT NULL)")
    db.execute("""CREATE TABLE IF NOT EXISTS users (
        id TEXT PRIMARY KEY, username TEXT NOT NULL UNIQUE COLLATE NOCASE,
        salt TEXT NOT NULL, verifier TEXT NOT NULL,
        blocked INTEGER NOT NULL DEFAULT 0 CHECK(blocked IN (0,1))
    )""")
    if "owner_id" not in {r[1] for r in db.execute("PRAGMA table_info(sessions)")}:
        db.execute("ALTER TABLE sessions ADD COLUMN owner_id TEXT NOT NULL DEFAULT 'admin'")
    db.execute("CREATE INDEX IF NOT EXISTS sessions_owner ON sessions(owner_id)")


def derive(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), ROUNDS).hex()


def digest(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def set_password(path: Path, password: str):
    if not valid_new_password(password):
        raise ValueError("Password must contain "+PASSWORD_DESCRIPTION)
    salt = secrets.token_hex(16)
    verifier = derive(password, salt)
    with closing(connect(path)) as db, db:
        db.execute("INSERT OR REPLACE INTO admin VALUES (1, ?, ?)", (salt, verifier))
        db.execute("DELETE FROM sessions WHERE owner_id='admin'")
        db.execute("DELETE FROM login_limit")
        db.execute("DELETE FROM metadata WHERE key=?", (SETUP_KEY,))


def configured(path):
    with closing(connect(path)) as db:
        return db.execute("SELECT 1 FROM admin WHERE id=1").fetchone() is not None


def login(path, username, password):
    # Non-HTTP callers must also reject malformed Unicode cleanly.
    if not isinstance(username,str) or not isinstance(password,str) or len(username)>64 or len(password)>PASSWORD_MAX:
        return None,401
    try:
        username.encode("utf-8")
        password.encode("utf-8")
    except UnicodeError:
        return None,401
    now = int(time.time())
    with closing(connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        limit = db.execute("SELECT count, until FROM login_limit WHERE id=1").fetchone()
        count = limit[0] if limit and limit[1] > now else 0
        until = limit[1] if limit and limit[1] > now else now + 60
        if count >= 5:
            return None, 429
        if username == "admin":
            record = db.execute("SELECT salt, verifier, 'admin', 0 FROM admin WHERE id=1").fetchone()
        else:
            record = db.execute("SELECT salt, verifier, id, blocked FROM users WHERE username=?", (username,)).fetchone()
        candidate = derive(password, record[0] if record else "00" * 16)
        if not record or not hmac.compare_digest(candidate, record[1]) or record[3]:
            db.execute("INSERT OR REPLACE INTO login_limit VALUES (1, ?, ?)", (count + 1, until))
            return None, 401
        token = secrets.token_urlsafe(32)
        db.execute("DELETE FROM login_limit")
        db.execute("DELETE FROM sessions WHERE expires <= ?", (now,))
        db.execute("INSERT INTO sessions(digest,expires,owner_id) VALUES (?, ?, ?)", (digest(token), now + SESSION_SECONDS, record[2]))
        return token, 200


def valid(path, token):
    if not token or len(token) != 43:
        return None
    with closing(connect(path)) as db:
        row=db.execute("""SELECT s.owner_id, u.username, u.blocked FROM sessions s
            LEFT JOIN users u ON u.id=s.owner_id WHERE s.digest=? AND s.expires>?""",
            (digest(token),int(time.time()))).fetchone()
        if not row:
            return None
        if row[0]=="admin":
            return {"id":"admin","username":"admin","role":"admin"}
        if row[1] is not None and not row[2]:
            return {"id":row[0],"username":row[1],"role":"user"}
        return None


def revoke(path, token):
    if token and len(token) == 43:
        with closing(connect(path)) as db, db:
            db.execute("DELETE FROM sessions WHERE digest=?", (digest(token),))



def user_list(path):
    with closing(connect(path)) as db:
        return [{"id":row[0],"username":row[1],"role":"user","blocked":bool(row[2])}
                for row in db.execute("SELECT id,username,blocked FROM users ORDER BY username")]


def user_create(path, username, password):
    if not isinstance(username,str) or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}",username) or username.lower()=="admin":
        raise ValueError("invalid_username")
    if not valid_new_password(password):
        raise ValueError("invalid_password")
    uid=str(uuid4())
    salt=secrets.token_hex(16)
    verifier=derive(password,salt)
    try:
        with closing(connect(path)) as db,db:
            db.execute("INSERT INTO users(id,username,salt,verifier) VALUES (?,?,?,?)",(uid,username,salt,verifier))
    except sqlite3.IntegrityError:
        raise ValueError("username_exists") from None
    return {"id":uid,"username":username,"role":"user","blocked":False}


def user_change(path, uid, action, password=None):
    if action=="password":
        if not valid_new_password(password):
            raise ValueError("invalid_password")
        salt=secrets.token_hex(16)
        verifier=derive(password,salt)
    with closing(connect(path)) as db,db:
        db.execute("BEGIN IMMEDIATE")
        row=db.execute("SELECT username,blocked FROM users WHERE id=?",(uid,)).fetchone()
        if row is None:
            raise LookupError("user_not_found")
        if action=="delete":
            db.execute("DELETE FROM users WHERE id=?",(uid,))
        elif action=="password":
            db.execute("UPDATE users SET salt=?,verifier=? WHERE id=?",(salt,verifier,uid))
        elif action in ("block","unblock"):
            db.execute("UPDATE users SET blocked=? WHERE id=?",(int(action=="block"),uid))
        elif action!="revoke":
            raise ValueError("invalid_action")
        db.execute("DELETE FROM sessions WHERE owner_id=?",(uid,))
    return {"ok":True}


def issue_setup_code(path):
    """Local operator only. Never return the setup code via HTTP."""
    code=secrets.token_urlsafe(32)
    with closing(connect(path)) as db,db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM admin WHERE id=1").fetchone():
            raise ValueError("admin_exists")
        db.execute("INSERT OR REPLACE INTO metadata VALUES (?,?)",
                   (SETUP_KEY,str(int(time.time())+SETUP_TTL)+":"+digest(code)))
    return code


def create_admin(path,code,password):
    if not valid_new_password(password):
        raise ValueError("invalid_password")
    if not isinstance(code,str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}",code):
        raise ValueError("setup_code_invalid")
    with closing(connect(path)) as db,db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM admin WHERE id=1").fetchone():
            raise ValueError("admin_exists")
        row=db.execute("SELECT value FROM metadata WHERE key=?", (SETUP_KEY,)).fetchone()
        if not row:
            raise ValueError("setup_code_invalid")
        try:
            expires,expected=row[0].split(":",1)
            if int(expires)<=int(time.time()) or not hmac.compare_digest(expected,digest(code)):
                raise ValueError()
        except (ValueError,TypeError):
            raise ValueError("setup_code_invalid") from None
        salt=secrets.token_hex(16)
        db.execute("INSERT INTO admin VALUES (1,?,?)",(salt,derive(password,salt)))
        db.execute("DELETE FROM metadata WHERE key=?", (SETUP_KEY,))
        db.execute("DELETE FROM login_limit")
        db.execute("DELETE FROM sessions WHERE owner_id='admin'")


def change_admin_password(path,token,current,password):
    """Reauthenticate and recheck the session inside the write transaction."""
    if not valid_new_password(password):
        return "invalid_password"
    if not isinstance(current,str) or not 1<=len(current)<=PASSWORD_MAX:
        return "invalid_current_password"
    try:
        current.encode("utf-8")
    except UnicodeError:
        return "invalid_current_password"
    if not isinstance(token,str) or len(token)!=43:
        return "session_expired"
    with closing(connect(path)) as db,db:
        db.execute("BEGIN IMMEDIATE")
        now=int(time.time())
        if not db.execute("SELECT 1 FROM sessions WHERE digest=? AND owner_id='admin' AND expires>?",(digest(token),now)).fetchone():
            return "session_expired"
        limit=db.execute("SELECT count,until FROM login_limit WHERE id=1").fetchone()
        count=limit[0] if limit and limit[1]>now else 0
        until=limit[1] if limit and limit[1]>now else now+60
        if count>=5:
            return "rate_limited"
        row=db.execute("SELECT salt,verifier FROM admin WHERE id=1").fetchone()
        if not row or not hmac.compare_digest(derive(current,row[0]),row[1]):
            db.execute("INSERT OR REPLACE INTO login_limit VALUES (1,?,?)",(count+1,until))
            return "invalid_current_password"
        salt=secrets.token_hex(16)
        db.execute("UPDATE admin SET salt=?,verifier=? WHERE id=1",(salt,derive(password,salt)))
        db.execute("DELETE FROM sessions WHERE owner_id='admin'")
        db.execute("DELETE FROM login_limit")
        db.execute("DELETE FROM metadata WHERE key=?", (SETUP_KEY,))
    return "ok"
