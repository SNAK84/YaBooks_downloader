"""Scoped machine credential and explicit, non-destructive file export."""
import hashlib
import hmac
import os
import secrets
import shutil
import sqlite3
import tempfile
import time
from contextlib import closing
from pathlib import Path
from fastapi import HTTPException
from server import audio_export, metadata, queue, storage


def migrate(db):
    db.execute("CREATE TABLE IF NOT EXISTS integration_jobs (job_id TEXT PRIMARY KEY)")
    db.execute("CREATE TABLE IF NOT EXISTS exports (job_id TEXT PRIMARY KEY, filename TEXT NOT NULL, exported_at INTEGER NOT NULL)")


def key_status(path):
    with closing(sqlite3.connect(path,timeout=5)) as db:
        return db.execute("SELECT 1 FROM metadata WHERE key='integration_key'").fetchone() is not None


def rotate_key(path):
    key = secrets.token_urlsafe(32)
    with closing(sqlite3.connect(path,timeout=5)) as db, db:
        db.execute("INSERT OR REPLACE INTO metadata VALUES (?,?)",("integration_key",hashlib.sha256(key.encode()).hexdigest()))
    return key


def revoke_key(path):
    with closing(sqlite3.connect(path,timeout=5)) as db, db:
        db.execute("DELETE FROM metadata WHERE key='integration_key'")


def require_key(path, header):
    if not header or not header.startswith("Bearer ") or len(header)!=50:
        raise HTTPException(401,"Integration key required")
    token=header[7:]
    with closing(sqlite3.connect(path,timeout=5)) as db:
        row=db.execute("SELECT value FROM metadata WHERE key='integration_key'").fetchone()
    if row is None or not hmac.compare_digest(row[0],hashlib.sha256(token.encode()).hexdigest()):
        raise HTTPException(401,"Invalid integration key")


def own_job(path, job_id):
    with closing(sqlite3.connect(path,timeout=5)) as db:
        if not db.execute("SELECT 1 FROM integration_jobs WHERE job_id=?",(job_id,)).fetchone():
            raise HTTPException(404,"Job not found")
    return queue.get(path,job_id)


def export_dir(db_path=None):
    if db_path is None:
        return Path("/bookorbit-drop") if os.environ.get("YABOOKS_EXPORT_ENABLED","0")=="1" else None
    value=storage.load(db_path).export
    if not value:
        return None
    try:
        dest=storage.directory(db_path,value)
        return dest if dest.is_dir() else None
    except storage.StorageError:
        return None


def audio_export_dir(db_path):
    value=storage.load(db_path).export_audio
    if not value:
        return None
    try:
        dest=storage.directory(db_path,value)
        return dest if dest.is_dir() else None
    except storage.StorageError:
        return None


def export_local(path, job_id):
    job=queue.get(path,job_id)
    if job["format"] in audio_export.FORMATS:
        return audio_export.export(path,job,audio_export_dir(path))
    return export(path,job_id,export_dir(path))


def export_status(path, job_id):
    with closing(sqlite3.connect(path,timeout=5)) as db:
        row=db.execute("SELECT filename,exported_at FROM exports WHERE job_id=?",(job_id,)).fetchone()
    return {"exported":bool(row),"filename":row[0] if row else None,"exported_at":row[1] if row else None}


def export(path, job_id, dest):
    if dest is None:
        raise HTTPException(409,"Export disabled")
    job=queue.get(path,job_id)
    if job["status"]!="completed" or job["format"]!="epub":
        raise HTTPException(409,"Completed EPUB required")
    if not dest.is_dir() or dest.is_symlink():
        raise HTTPException(503,"Export directory unavailable")
    source=storage.result_file(path,job)
    name=metadata.attachment_name(job)
    filename=name[:-5]+" ["+job["id"]+"].epub"
    temp=None
    try:
        with closing(sqlite3.connect(path,timeout=5)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row=db.execute("SELECT filename,exported_at FROM exports WHERE job_id=?",(job_id,)).fetchone()
            if row:
                return {"exported":True,"filename":row[0],"exported_at":row[1],"already_exported":True}
            if not source.is_file() or source.is_symlink() or source.stat().st_size!=job["size_bytes"]:
                raise HTTPException(409,"Result missing or changed")
            with source.open("rb") as src, tempfile.NamedTemporaryFile(dir=dest,prefix=".yabooks-",suffix=".part",delete=False) as out:
                temp=Path(out.name)
                shutil.copyfileobj(src,out,1024*1024)
                out.flush()
                os.fchmod(out.fileno(),0o660)
                os.fsync(out.fileno())
            # Publish a complete file without replacing any existing destination.
            os.link(temp,dest/filename)
            now=int(time.time())
            db.execute("INSERT INTO exports VALUES (?,?,?)",(job_id,filename,now))
            return {"exported":True,"filename":filename,"exported_at":now,"already_exported":False}
    except FileExistsError:
        raise HTTPException(409,"Export destination already exists") from None
    except OSError:
        raise HTTPException(503,"Export filesystem error") from None
    finally:
        if temp is not None:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
