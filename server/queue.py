"""Persistent queue; no external network or file operations."""
import sqlite3
import json
import os
from pathlib import Path
import time
from contextlib import closing
from uuid import uuid4, UUID

from fastapi import HTTPException
from server import progress, storage, resume_cache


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
    for column in ("book_title", "authors", "series", "series_index", "audio_result", "catalog_id"):
        if column not in cols:
            db.execute("ALTER TABLE jobs ADD COLUMN " + column + " TEXT NOT NULL DEFAULT ''")
    for column,definition in (("audio_quality","TEXT NOT NULL DEFAULT 'max'"),("audio_bitrate","INTEGER NOT NULL DEFAULT 0"),("batch_id","TEXT NOT NULL DEFAULT ''"),("audio_vbr","TEXT NOT NULL DEFAULT 'off'"),("source_job_id","TEXT NOT NULL DEFAULT ''"),("result_dir","TEXT NOT NULL DEFAULT ''"),("work_dir","TEXT NOT NULL DEFAULT ''"),("elapsed_ms","INTEGER NOT NULL DEFAULT 0"),("restart_pending","INTEGER NOT NULL DEFAULT 0")):
        if column not in cols:
            db.execute("ALTER TABLE jobs ADD COLUMN "+column+" "+definition)
    if upgrade:
        fields = ["id","source_url","title","format","status","created_at","updated_at","provider","size_bytes","error","book_title","authors","series","series_index"]
        fields = ",".join(f for f in fields if f in original_cols)
        db.execute("INSERT INTO jobs("+fields+") SELECT "+fields+" FROM jobs_legacy")
    if legacy or upgrade:
        db.execute("DROP TABLE jobs_legacy")


def connect(path):
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    return db


def create(path, source_url, title, format, provider='pending', skip_completed=False, integration=False, audio_quality='max', audio_bitrate=0, batch_id='', audio_vbr="off", catalog_id=""):
    now = int(time.time())
    job_id = str(uuid4())
    try:
        with closing(connect(path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if skip_completed and db.execute("SELECT 1 FROM jobs WHERE source_url=? AND format=? AND provider=? AND status='completed' LIMIT 1", (source_url,format,provider)).fetchone():
                raise HTTPException(409, "Completed job already exists")
            db.execute("INSERT INTO jobs(id,source_url,title,format,status,created_at,updated_at,provider,audio_quality,audio_bitrate,batch_id,audio_vbr,catalog_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (job_id, source_url, title, format, "queued", now, now, provider,audio_quality,audio_bitrate,batch_id,audio_vbr,catalog_id))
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
    transitions={"pause":({"queued","running"},"paused"),"resume":({"paused"},"queued"),
                 "cancel":({"queued","running","paused","failed"},"canceled"),
                 "retry":({"failed"},"queued"),"restart":({"failed","paused"},"queued")}
    allowed,after=transitions[action]
    with closing(connect(path)) as db,db:
        db.execute("BEGIN IMMEDIATE")
        row=db.execute("SELECT * FROM jobs WHERE id=?",(job_id,)).fetchone()
        if row is None:
            raise HTTPException(404,"Job not found")
        if row["status"]==after and action!="restart":
            return dict(row)
        if row["status"] not in allowed:
            raise HTTPException(409,"Invalid job transition")
        if action=="restart" and not resume_cache.eligible(dict(row)):
            raise HTTPException(409,"Restart is only available for resumable Yandex jobs")
        try:
            if action=="restart":
                db.execute("UPDATE jobs SET status=?,updated_at=?,error='',elapsed_ms=0,restart_pending=1 WHERE id=?",(after,int(time.time()),job_id))
            else:
                db.execute("UPDATE jobs SET status=?,updated_at=?,error='' WHERE id=?",(after,int(time.time()),job_id))
        except sqlite3.IntegrityError:
            raise HTTPException(409,"Active job already exists") from None
        result=dict(db.execute("SELECT * FROM jobs WHERE id=?",(job_id,)).fetchone())
    if action=="cancel":
        try:
            active=progress.is_active(storage.work_file(path,result))
        except storage.StorageError:
            active=False
        if not active:
            result["cleanup_pending"]=not resume_cache.cleanup_job(path,result)
    return result


def add_elapsed(path,job_id,delta):
    if delta<=0:
        return
    with closing(connect(path)) as db,db:
        db.execute("UPDATE jobs SET elapsed_ms=elapsed_ms+? WHERE id=? AND status='running'",(int(delta),job_id))


def clear_restart(path,job_id):
    with closing(connect(path)) as db,db:
        db.execute("UPDATE jobs SET restart_pending=0 WHERE id=? AND status='running'",(job_id,))


def recover(path):
    with closing(connect(path)) as db, db:
        db.execute("UPDATE jobs SET status='queued', updated_at=? WHERE status='running'", (int(time.time()),))
        terminal=[dict(row) for row in db.execute("SELECT * FROM jobs WHERE status IN ('completed','canceled') AND (provider='yandex' OR source_job_id<>'') AND work_dir<>''")]
    for row in terminal:
        resume_cache.cleanup_job(path,row)


def claim(path, providers=("direct",),include_local=False):
    with closing(connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if not providers and not include_local:
            return None
        marks = ",".join("?" for _ in providers) or "NULL"
        local=" OR (provider='pending' AND source_job_id<>'')" if include_local else ""
        row = db.execute("SELECT * FROM jobs WHERE status='queued' AND (provider IN ("+marks+")"+local+") ORDER BY created_at,rowid LIMIT 1",providers).fetchone()
        if not row:
            return None
        settings=storage.load_db(db)
        resume=resume_cache.persistent_job(dict(row)) and bool(row["work_dir"])
        result_dir=row["result_dir"] if resume and row["result_dir"] else settings.result_for(row["format"])
        work_dir=row["work_dir"] if resume else settings.work
        db.execute("UPDATE jobs SET status='running',updated_at=?,result_dir=?,work_dir=? WHERE id=?", (int(time.time()),result_dir,work_dir,row["id"]))
        return dict(db.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone())


def finish(path, job_id, status, size=0, error="", metadata=None,audio_result=None):
    with closing(connect(path)) as db, db:
        changed=db.execute("UPDATE jobs SET status=?,size_bytes=?,error=?,updated_at=? WHERE id=? AND status='running'", (status,size,error,int(time.time()),job_id)).rowcount
        if changed and status=="completed" and audio_result:
            db.execute("UPDATE jobs SET audio_result=? WHERE id=?",(json.dumps(audio_result,allow_nan=False),job_id))
        if changed and status == "completed" and metadata:
            db.execute("UPDATE jobs SET book_title=?,authors=?,series=?,series_index=? WHERE id=? AND status='completed'",
                       tuple(metadata[k] for k in ("book_title","authors","series","series_index"))+(job_id,))
        return bool(changed)


def update_metadata(path, job_id, metadata):
    with closing(connect(path)) as db, db:
        db.execute("UPDATE jobs SET book_title=?,authors=?,series=?,series_index=? WHERE id=? AND status='completed'",
                   tuple(metadata[k] for k in ("book_title","authors","series","series_index"))+(job_id,))
    return get(path,job_id)


def completed_epubs(path, after, limit):
    with closing(connect(path)) as db:
        rows = db.execute("SELECT * FROM jobs WHERE status='completed' AND format='epub' AND id>? ORDER BY id LIMIT ?", (after,limit)).fetchall()
        return [dict(row) for row in rows]


def safe_id(value):
    try:
        if str(UUID(value))==value:
            return value
    except (ValueError,TypeError):
        pass
    raise HTTPException(422,"Invalid job ID")


def create_local(path, parent, mode, bitrate, vbr):
    from server import metadata
    safe_id(parent)
    now=int(time.time())
    jid=str(uuid4())
    try:
        with closing(connect(path)) as db,db:
            db.execute("BEGIN IMMEDIATE")
            row=db.execute("SELECT * FROM jobs WHERE id=?",(parent,)).fetchone()
            if not row or row["status"]!="completed" or row["format"] not in ("mp3","m4a"):
                raise HTTPException(409,"Completed chapter archive required")
            source=storage.result_file(path,dict(row))
            if not source.is_file() or source.is_symlink() or source.stat().st_size!=row["size_bytes"]:
                raise HTTPException(409,"Source file unavailable")
            db.execute("INSERT INTO jobs(id,source_url,title,format,status,created_at,updated_at,provider,audio_quality,audio_bitrate,audio_vbr,source_job_id,book_title,authors,series,series_index) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (jid,row["source_url"],row["title"],mode,"queued",now,now,"pending",row["audio_quality"],bitrate,vbr,parent,row["book_title"],row["authors"],row["series"],row["series_index"]))
            return dict(db.execute("SELECT * FROM jobs WHERE id=?",(jid,)).fetchone())
    except sqlite3.IntegrityError:
        raise HTTPException(409,"Active job already exists") from None


def delete_finished(path,jid):
    from server import metadata
    safe_id(jid)
    staged=None
    source=None
    try:
        with closing(connect(path)) as db,db:
            db.execute("BEGIN IMMEDIATE")
            row=db.execute("SELECT * FROM jobs WHERE id=?",(jid,)).fetchone()
            if row is None:
                raise HTTPException(404,"Job not found")
            if row["status"] not in ("completed","failed","canceled"):
                raise HTTPException(409,"Only finished jobs can be deleted")
            if db.execute("SELECT 1 FROM jobs WHERE source_job_id=? AND status IN ('queued','running','paused','failed')",(jid,)).fetchone():
                raise HTTPException(409,"File is needed by a conversion job")
            if row["status"]=="completed":
                source=storage.result_file(path,dict(row))
                if row["result_dir"] and not source.parent.is_dir():
                    raise HTTPException(409,"Result directory unavailable")
                if source.is_symlink():
                    raise HTTPException(409,"Unexpected file type")
                if source.exists():
                    if not source.is_file():
                        raise HTTPException(409,"Unexpected file type")
                    staged=source.with_name(".deleted-"+str(uuid4()))
                    os.rename(source,staged)
            db.execute("DELETE FROM exports WHERE job_id=?",(jid,))
            db.execute("DELETE FROM integration_jobs WHERE job_id=?",(jid,))
            db.execute("DELETE FROM jobs WHERE id=?",(jid,))
    except Exception:
        if staged is not None and staged.exists():
            os.rename(staged,source)
        raise
    cleanup_pending=not resume_cache.cleanup_job(path,dict(row))
    if staged is not None:
        try:
            staged.unlink(missing_ok=True)
        except OSError:
            cleanup_pending=True
    for p in (path.parent/"covers").glob(jid+"-*.jpg"):
        try:
            p.unlink()
        except OSError:
            cleanup_pending=True
    return {"deleted":True,"cleanup_pending":cleanup_pending}
