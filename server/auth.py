"""Local administrator and persistent opaque sessions."""
import hashlib
import hmac
import secrets
import time
from contextlib import closing
from pathlib import Path
import sqlite3

ROUNDS = 600_000
SESSION_SECONDS = 7 * 24 * 3600


def connect(path):
    return sqlite3.connect(path, timeout=10)


def migrate(db):
    db.execute("CREATE TABLE IF NOT EXISTS admin (id INTEGER PRIMARY KEY CHECK(id=1), salt TEXT NOT NULL, verifier TEXT NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS sessions (digest TEXT PRIMARY KEY, expires INTEGER NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS login_limit (id INTEGER PRIMARY KEY CHECK(id=1), count INTEGER NOT NULL, until INTEGER NOT NULL)")


def derive(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), ROUNDS).hex()


def digest(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def set_password(path: Path, password: str):
    if not 12 <= len(password) <= 128:
        raise ValueError("Password must contain 12–128 characters")
    salt = secrets.token_hex(16)
    verifier = derive(password, salt)
    with closing(connect(path)) as db, db:
        db.execute("INSERT OR REPLACE INTO admin VALUES (1, ?, ?)", (salt, verifier))
        db.execute("DELETE FROM sessions")
        db.execute("DELETE FROM login_limit")


def configured(path):
    with closing(connect(path)) as db:
        return db.execute("SELECT 1 FROM admin WHERE id=1").fetchone() is not None


def login(path, username, password):
    now = int(time.time())
    with closing(connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        limit = db.execute("SELECT count, until FROM login_limit WHERE id=1").fetchone()
        count = limit[0] if limit and limit[1] > now else 0
        until = limit[1] if limit and limit[1] > now else now + 60
        if count >= 5:
            return None, 429
        admin = db.execute("SELECT salt, verifier FROM admin WHERE id=1").fetchone()
        candidate = derive(password, admin[0] if admin else "00" * 16)
        if not admin or not hmac.compare_digest(candidate, admin[1]) or username != "admin":
            db.execute("INSERT OR REPLACE INTO login_limit VALUES (1, ?, ?)", (count + 1, until))
            return None, 401
        token = secrets.token_urlsafe(32)
        db.execute("DELETE FROM login_limit")
        db.execute("DELETE FROM sessions WHERE expires <= ?", (now,))
        db.execute("INSERT INTO sessions VALUES (?, ?)", (digest(token), now + SESSION_SECONDS))
        return token, 200


def valid(path, token):
    if not token or len(token) != 43:
        return False
    with closing(connect(path)) as db:
        return db.execute("SELECT 1 FROM sessions WHERE digest=? AND expires>?", (digest(token), int(time.time()))).fetchone() is not None


def revoke(path, token):
    if token and len(token) == 43:
        with closing(connect(path)) as db, db:
            db.execute("DELETE FROM sessions WHERE digest=?", (digest(token),))
