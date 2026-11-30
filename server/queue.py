"""Persistent queue; no external network or file operations."""
import sqlite3
import time
from contextlib import closing
from uuid import uuid4

from fastapi import HTTPException
from server import progress


def migrate(db):
    cols = {r[1] for r in db.execute("PRAGMA table_info(jobs)")}
    original_cols = cols.copy()
    legacy = bool(cols) and "provider" not in cols
    definition = db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='jobs'").fetchone()
    upgrade = bool(cols) and not legacy and "'yandex'" not in definition[0]
    if legacy or upgrade:
        db.execute("DROP INDEX IF EXISTS jobs_active_unique")
        db.execute("ALTER TABLE jobs RENAME TO jobs_legacy")
    db.execute("""CREATE TABLE IF NOT EXISTS jobs (
        id TEXT PRIMARY KEY, source_url TEXT NOT NULL, title TEXT NOT NULL,
        format TEXT NOT NULL CHECK(format IN ('epub','cbz','m4a','mp3','m4b')),
        status TEXT NOT NULL CHECK(status IN ('queued','paused','canceled','running','completed','failed')),
        created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
        provider TEXT NOT NULL DEFAULT 'pending' CHECK(provider IN ('pending','direct','yandex')),
        size_bytes INTEGER NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT ''
    )""")
    if legacy:
        db.execute("INSERT INTO jobs(id,source_url,title,format,status,created_at,updated_at) SELECT id,source_url,title,format,status,created_at,updated_at FROM jobs_legacy")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS jobs_active_unique ON jobs(source_url,format) WHERE status IN ('queued','paused','running')")
    cols = {r[1] for r in db.execute("PRAGMA table_info(jobs)")}
    for column in ("book_title", "authors", "series", "series_index"):
        if column not in cols:
            db.execute("ALTER TABLE jobs ADD COLUMN " + column + " TEXT NOT NULL DEFAULT ''")
    for column,definition in (("audio_quality","TEXT NOT NULL DEFAULT 'max'"),("audio_bitrate","INTEGER NOT NULL DEFAULT 0"),("batch_id","TEXT NOT NULL DEFAULT ''"),("audio_vbr","TEXT NOT NULL DEFAULT 'off'")):
        if column not in cols:
            db.execute("ALTER TABLE jobs ADD COLUMN "+column+" "+definition)
    if upgrade:
        fields = ["id","source_url","title","format","status","created_at","updated_at","provider","size_bytes","error","book_title","authors","series","series_index"]
        fields = ",".join(f for f in fields if f in original_cols)
        db.execute("INSERT INTO jobs("+fields+") SELECT "+fields+" FROM jobs_legacy")
    if legacy or upgrade:
        db.execute("DROP TABLE jobs_legacy")


def connect(path):
    db = sqlite3.connect(path, timeout=5)
    db.row_factory = sqlite3.Row
    return db


def create(path, source_url, title, format, provider='pending', skip_completed=False, integration=False, audio_quality='max', audio_bitrate=0, batch_id='', audio_vbr="off"):
    now = int(time.time())
    job_id = str(uuid4())
    try:
        with closing(connect(path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if skip_completed and db.execute("SELECT 1 FROM jobs WHERE source_url=? AND format=? AND provider=? AND status='completed' LIMIT 1", (source_url,format,provider)).fetchone():
                raise HTTPException(409, "Completed job already exists")
            db.execute("INSERT INTO jobs(id,source_url,title,format,status,created_at,updated_at,provider,audio_quality,audio_bitrate,batch_id,audio_vbr) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                       (job_id, source_url, title, format, "queued", now, now, provider,audio_quality,audio_bitrate,batch_id,audio_vbr))
            if integration:
                db.execute("INSERT INTO integration_jobs VALUES (?)",(job_id,))
            return dict(db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())
    except sqlite3.IntegrityError:
        raise HTTPException(409, "Active job already exists") from None


def list_jobs(path, status, limit, offset, scope="all"):
    conditions = []
    args = ()
    if status:
        conditions.append("status=?")
        args = (status,)
    if scope == "active":
        conditions.append("status IN ('queued','running','paused')")
    elif scope == "history":
        conditions.append("status IN ('completed','failed','canceled')")
    where = " WHERE " + " AND ".join(conditions) if conditions else ""
    with closing(connect(path)) as db:
        total = db.execute("SELECT count(*) FROM jobs" + where, args).fetchone()[0]
        rows = db.execute("SELECT * FROM jobs" + where + " ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?", args + (limit, offset)).fetchall()
        counts = {row[0]:row[1] for row in db.execute("SELECT status,count(*) FROM jobs GROUP BY status")}
        batches={}
        for row in rows:
            bid=row["batch_id"]
            if bid and bid not in batches:
                batches[bid]={r[0]:r[1] for r in db.execute("SELECT status,count(*) FROM jobs WHERE batch_id=? GROUP BY status",(bid,))}
    return {"batches":batches,"items": [progress.attach(path,dict(row)) for row in rows], "total": total, "limit": limit, "offset": offset, "counts":counts}


def get(path, job_id):
    with closing(connect(path)) as db:
        row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "Job not found")
        return dict(row)


def transition(path, job_id, action):
    transitions = {"pause": ("queued", "paused"), "resume": ("paused", "queued"), "cancel": (None, "canceled"), "retry": ("failed", "queued")}
    before, after = transitions[action]
    with closing(connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "Job not found")
        if row["status"] == after:
            return dict(row)
        if row["status"] in ("canceled", "running", "completed") or (before and row["status"] != before):
            raise HTTPException(409, "Invalid job transition")
        try:
            db.execute("UPDATE jobs SET status=?,updated_at=?,error='' WHERE id=?", (after,int(time.time()),job_id))
        except sqlite3.IntegrityError:
            raise HTTPException(409, "Active job already exists") from None
        return dict(db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())


def recover(path):
    with closing(connect(path)) as db, db:
        db.execute("UPDATE jobs SET status='queued', updated_at=? WHERE status='running'", (int(time.time()),))


def claim(path, providers=("direct",)):
    with closing(connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if not providers:
            return None
        marks = ",".join("?" for _ in providers)
        row = db.execute("SELECT * FROM jobs WHERE status='queued' AND provider IN ("+marks+") ORDER BY created_at,rowid LIMIT 1",providers).fetchone()
        if not row:
            return None
        db.execute("UPDATE jobs SET status='running',updated_at=? WHERE id=?", (int(time.time()),row["id"]))
        return dict(row)


def finish(path, job_id, status, size=0, error="", metadata=None):
    with closing(connect(path)) as db, db:
        db.execute("UPDATE jobs SET status=?,size_bytes=?,error=?,updated_at=? WHERE id=? AND status='running'", (status,size,error,int(time.time()),job_id))
        if status == "completed" and metadata:
            db.execute("UPDATE jobs SET book_title=?,authors=?,series=?,series_index=? WHERE id=? AND status='completed'",
                       tuple(metadata[k] for k in ("book_title","authors","series","series_index"))+(job_id,))


def update_metadata(path, job_id, metadata):
    with closing(connect(path)) as db, db:
        db.execute("UPDATE jobs SET book_title=?,authors=?,series=?,series_index=? WHERE id=? AND status='completed'",
                   tuple(metadata[k] for k in ("book_title","authors","series","series_index"))+(job_id,))
    return get(path,job_id)


def completed_epubs(path, after, limit):
    with closing(connect(path)) as db:
        rows = db.execute("SELECT * FROM jobs WHERE status='completed' AND format='epub' AND id>? ORDER BY id LIMIT ?", (after,limit)).fetchall()
        return [dict(row) for row in rows]
