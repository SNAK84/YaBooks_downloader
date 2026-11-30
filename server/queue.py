"""Persistent queue; no external network or file operations."""
import sqlite3
import time
from contextlib import closing
from uuid import uuid4

from fastapi import HTTPException


def migrate(db):
    db.execute("""CREATE TABLE IF NOT EXISTS jobs (
        id TEXT PRIMARY KEY, source_url TEXT NOT NULL, title TEXT NOT NULL,
        format TEXT NOT NULL CHECK(format IN ('epub','cbz','m4a','mp3','m4b')),
        status TEXT NOT NULL CHECK(status IN ('queued','paused','canceled')),
        created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
    )""")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS jobs_active_unique ON jobs(source_url, format) WHERE status IN ('queued','paused')")


def connect(path):
    db = sqlite3.connect(path, timeout=5)
    db.row_factory = sqlite3.Row
    return db


def create(path, source_url, title, format):
    now = int(time.time())
    job_id = str(uuid4())
    try:
        with closing(connect(path)) as db, db:
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?)",
                       (job_id, source_url, title, format, "queued", now, now))
            return dict(db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())
    except sqlite3.IntegrityError:
        raise HTTPException(409, "Active job already exists") from None


def list_jobs(path, status, limit, offset):
    where = " WHERE status=?" if status else ""
    args = (status,) if status else ()
    with closing(connect(path)) as db:
        total = db.execute("SELECT count(*) FROM jobs" + where, args).fetchone()[0]
        rows = db.execute("SELECT * FROM jobs" + where + " ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?", args + (limit, offset)).fetchall()
        return {"items": [dict(row) for row in rows], "total": total, "limit": limit, "offset": offset}


def get(path, job_id):
    with closing(connect(path)) as db:
        row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "Job not found")
        return dict(row)


def transition(path, job_id, action):
    transitions = {"pause": ("queued", "paused"), "resume": ("paused", "queued"), "cancel": (None, "canceled")}
    before, after = transitions[action]
    with closing(connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "Job not found")
        if row["status"] == after:
            return dict(row)
        if row["status"] == "canceled" or (before and row["status"] != before):
            raise HTTPException(409, "Invalid job transition")
        db.execute("UPDATE jobs SET status=?, updated_at=? WHERE id=?", (after, int(time.time()), job_id))
        return dict(db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())
