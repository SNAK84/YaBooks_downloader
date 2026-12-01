"""Scoped machine credential and explicit, non-destructive file export."""
import hashlib
import hmac
import os
import secrets
import stat
import sqlite3
import tempfile
import time
from contextlib import closing
from pathlib import Path
from fastapi import HTTPException
from server import audio_export, export_naming, metadata, queue, storage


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


def export_local(path, job_id, *, repeat=False):
    job=queue.get(path,job_id)
    settings=storage.load(path)
    if job["format"] in audio_export.FORMATS:
        return audio_export.export(path,job,audio_export_dir(path),settings.export_audio_layout,settings.export_audio_template,repeat=repeat)
    return export(path,job_id,export_dir(path),layout=settings.export_layout,template=settings.export_template,repeat=repeat)


def export_status(path, job_id):
    with closing(sqlite3.connect(path,timeout=5)) as db:
        row=db.execute("SELECT filename,exported_at FROM exports WHERE job_id=?",(job_id,)).fetchone()
    return {"exported":bool(row),"filename":row[0] if row else None,"exported_at":row[1] if row else None}


def export(path, job_id, dest, layout="flat", *, legacy_name=False, template="", repeat=False):
    if dest is None:
        raise HTTPException(409,"Export disabled")
    job=queue.get(path,job_id)
    if job["status"]!="completed" or job["format"]!="epub":
        raise HTTPException(409,"Completed EPUB required")
    if not dest.is_dir() or dest.is_symlink():
        raise HTTPException(503,"Export directory unavailable")
    temp=None
    try:
        # Machine handoff remains idempotent. Explicit manual repeats use current settings.
        with closing(sqlite3.connect(path,timeout=5)) as db:
            row=db.execute("SELECT filename,exported_at FROM exports WHERE job_id=?",(job_id,)).fetchone()
            if row and not repeat:
                return {"exported":True,"filename":row[0],"exported_at":row[1],"already_exported":True}
            previous=row
        source=storage.result_file(path,job)
        if template and not legacy_name:
            parts=export_naming.render(template,job,"epub")
        elif layout=="flat":
            name=metadata.attachment_name(job)
            filename=name[:-5]+" ["+job["id"]+"].epub" if legacy_name else name
            parts=(filename,)
        else:
            folders=audio_export.relative_parts(job,layout)
            parts=(*folders,folders[-1]+".epub")
        parent=audio_export.parent_directory(dest,parts[:-1])
        final=parent/parts[-1]
        if final.exists() or final.is_symlink():
            raise FileExistsError()
        # Copy into a hidden file on the destination filesystem, not a hardlink.
        fd=os.open(source,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,"rb") as src:
            before=os.fstat(src.fileno())
            if not stat.S_ISREG(before.st_mode) or not 0<before.st_size==job["size_bytes"]:
                raise HTTPException(409,"Result missing or changed")
            with tempfile.NamedTemporaryFile(dir=parent,prefix=".yabooks-",suffix=".part",delete=False) as out:
                temp=Path(out.name)
                count=0
                while chunk:=src.read(1024*1024):
                    count+=len(chunk)
                    if count>before.st_size:
                        raise HTTPException(409,"Result changed during export")
                    out.write(chunk)
                if count!=before.st_size:
                    raise HTTPException(409,"Result changed during export")
                out.flush()
                os.fchmod(out.fileno(),0o660)
                os.fsync(out.fileno())
            after=os.fstat(src.fileno())
            if (before.st_size,before.st_mtime_ns,before.st_ctime_ns)!=(after.st_size,after.st_mtime_ns,after.st_ctime_ns):
                raise HTTPException(409,"Result changed during export")
        with closing(sqlite3.connect(path,timeout=5)) as db,db:
            db.execute("BEGIN IMMEDIATE")
            row=db.execute("SELECT filename,exported_at FROM exports WHERE job_id=?",(job_id,)).fetchone()
            if row and (not repeat or row!=previous):
                return {"exported":True,"filename":row[0],"exported_at":row[1],"already_exported":True}
            current=db.execute("SELECT status,size_bytes,format FROM jobs WHERE id=?",(job_id,)).fetchone()
            if current!=("completed",job["size_bytes"],"epub"):
                raise HTTPException(409,"Result missing or changed")
            current_file=source.lstat()
            if (current_file.st_dev,current_file.st_ino,current_file.st_mtime_ns,current_file.st_ctime_ns)!=(before.st_dev,before.st_ino,before.st_mtime_ns,before.st_ctime_ns):
                raise HTTPException(409,"Result missing or changed")
            if any(p.is_symlink() for p in (dest,*final.parents)):
                raise HTTPException(409,"Export directory conflict")
            audio_export.publish_noreplace(temp,final)
            now=int(time.time())
            filename="/".join(parts)
            db.execute("INSERT INTO exports VALUES (?,?,?) ON CONFLICT(job_id) DO UPDATE SET filename=excluded.filename,exported_at=excluded.exported_at",(job_id,filename,now))
            return {"exported":True,"filename":filename,"exported_at":now,"already_exported":False}
    except FileExistsError:
        raise HTTPException(409,"Export destination already exists") from None
    except (OSError,storage.StorageError):
        raise HTTPException(503,"Export filesystem error") from None
    finally:
        if temp is not None:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
