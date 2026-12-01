"""Copy completed, authorized local audio artifacts into a selected library."""
import ctypes
import os
import re
import shutil
import sqlite3
import stat
import tempfile
import time
import zipfile
from contextlib import closing
from pathlib import Path

from fastapi import HTTPException
from server import export_naming, metadata, storage

FORMATS = ("m4a", "mp3", "m4b")


def component(value, fallback):
    name = metadata.clean(value)
    name = re.sub(r'[<>:"/\\|?*]', "_", name).strip(" .")
    name = name.encode("utf-8")[:180].decode("utf-8", "ignore").rstrip(" .")
    if not name or name.split(".")[0].upper() in {
        "CON", "PRN", "AUX", "NUL", *("COM"+str(i) for i in range(1,10)),
        *("LPT"+str(i) for i in range(1,10))
    }:
        return fallback
    return name


def relative_parts(job, layout="author_series_book"):
    if layout not in ("flat","author_book","author_series_book"):
        raise ValueError("Invalid export layout")
    author = component(job.get("authors"), "Неизвестный автор")
    series = component(job.get("series"), "")
    title = component(job.get("book_title") or job.get("title"), "Без названия")
    index = metadata.clean(job.get("series_index"), 20)
    if layout == "author_series_book" and series and re.fullmatch(r"[0-9]{1,6}(?:[.,][0-9]{1,4})?", index):
        index = index.replace(",", ".")
        whole, dot, fraction = index.partition(".")
        title = component(whole.zfill(2)+dot+fraction+". "+title, "Без названия")
    if layout == "flat":
        return (title,)
    return (author, series, title) if layout == "author_series_book" and series else (author, title)


def parent_directory(root, parts):
    current = root
    for part in parts:
        current = current / part
        try:
            current.mkdir(mode=0o770)
        except FileExistsError:
            pass
        if current.is_symlink() or not current.is_dir():
            raise HTTPException(409, "Export directory conflict")
    return current


def copy_member(src, destination, expected):
    with destination.open("xb") as out:
        count = 0
        while chunk := src.read(1024*1024):
            count += len(chunk)
            if count > expected:
                raise ValueError("Unexpected member size")
            out.write(chunk)
        if count != expected:
            raise ValueError("Incomplete member")
        out.flush()
        os.fchmod(out.fileno(), 0o660)
        os.fsync(out.fileno())


def stage_audio(src, stage, fmt, size):
    if fmt == "m4b":
        copy_member(src, stage/"01.m4b", size)
        return
    with zipfile.ZipFile(src) as archive:
        entries = archive.infolist()
        if not 1 <= len(entries) <= 10002:
            raise ValueError("Invalid archive count")
        names = set()
        chapters = []
        selected = []
        total = 0
        for info in entries:
            name = info.filename
            kind = stat.S_IFMT(info.external_attr >> 16)
            if (name in names or info.is_dir() or info.flag_bits & 1
                    or info.compress_type != zipfile.ZIP_STORED
                    or kind not in (0, stat.S_IFREG) or info.file_size <= 0):
                raise ValueError("Invalid archive member")
            names.add(name)
            total += info.file_size
            if total > size:
                raise ValueError("Archive exceeds source size")
            match = re.fullmatch(r"([0-9]{1,5})\."+fmt, name)
            if match:
                chapters.append(int(match[1]))
                selected.append(info)
            elif name == "cover.jpg":
                if info.file_size > 16*1024**2:
                    raise ValueError("Cover too large")
                selected.append(info)
            elif name == "metadata.json":
                if info.file_size > 65536:
                    raise ValueError("Metadata too large")
            else:
                raise ValueError("Unexpected archive member")
        if not chapters or sorted(chapters) != list(range(1, len(chapters)+1)):
            raise ValueError("Incomplete chapters")
        for info in selected:
            with archive.open(info) as member:
                copy_member(member, stage/info.filename, info.file_size)


def publish_noreplace(stage, final):
    # Linux renameat2: unlike os.rename, cannot replace even an empty directory.
    try:
        rename = ctypes.CDLL(None, use_errno=True).renameat2
    except AttributeError:
        raise OSError("Atomic no-replace rename unavailable") from None
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int,
                       ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(-100, os.fsencode(stage), -100, os.fsencode(final), 1):
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err))


def export(path, job, dest, layout="author_series_book", template="", *, repeat=False):
    if job["status"] != "completed" or job["format"] not in FORMATS:
        raise HTTPException(409, "Completed audiobook required")
    if dest is None:
        raise HTTPException(409, "Audio export disabled")
    if dest.is_symlink() or not dest.is_dir():
        raise HTTPException(503, "Export directory unavailable")
    jid = job["id"]
    stage = None
    try:
        with closing(sqlite3.connect(path, timeout=5)) as db:
            row = db.execute("SELECT filename,exported_at FROM exports WHERE job_id=?", (jid,)).fetchone()
            if row and not repeat:
                return {"exported": True, "filename": row[0], "exported_at": row[1], "already_exported": True}
            previous = row
        source = storage.result_file(path, job)
        parts = export_naming.render(template,job,"audio") if template else relative_parts(job, layout)
        parent = parent_directory(dest, parts[:-1])
        final = parent/parts[-1]
        if final.exists() or final.is_symlink():
            raise FileExistsError()
        if shutil.disk_usage(parent).free < job["size_bytes"]:
            raise HTTPException(503, "Not enough space for export")
        fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as src:
            before = os.fstat(src.fileno())
            if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size == job["size_bytes"]:
                raise HTTPException(409, "Result missing or changed")
            stage = Path(tempfile.mkdtemp(prefix=".yabooks-", dir=parent))
            stage_audio(src, stage, job["format"], before.st_size)
            after = os.fstat(src.fileno())
            if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                raise HTTPException(409, "Result changed during export")
        stage.chmod(0o770)
        # Keep the database write lock short: only publication and ledger update.
        with closing(sqlite3.connect(path, timeout=5)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT filename,exported_at FROM exports WHERE job_id=?", (jid,)).fetchone()
            if row and (not repeat or row != previous):
                return {"exported": True, "filename": row[0], "exported_at": row[1], "already_exported": True}
            current = db.execute("SELECT status,size_bytes,format FROM jobs WHERE id=?", (jid,)).fetchone()
            if current != ("completed", job["size_bytes"], job["format"]):
                raise HTTPException(409, "Result missing or changed")
            current_file = source.lstat()
            if (current_file.st_dev, current_file.st_ino, current_file.st_mtime_ns, current_file.st_ctime_ns) != (before.st_dev, before.st_ino, before.st_mtime_ns, before.st_ctime_ns):
                raise HTTPException(409, "Result missing or changed")
            # Refuse a destination replaced during staging (trusted mounted roots).
            if any(p.is_symlink() for p in (dest, *final.parents) if p != dest.parent):
                raise HTTPException(409, "Export directory conflict")
            publish_noreplace(stage, final)
            now = int(time.time())
            filename = "/".join(parts)
            db.execute("INSERT INTO exports VALUES (?,?,?) ON CONFLICT(job_id) DO UPDATE SET filename=excluded.filename,exported_at=excluded.exported_at", (jid, filename, now))
            return {"exported": True, "filename": filename, "exported_at": now, "already_exported": False}
    except (zipfile.BadZipFile, ValueError, RuntimeError):
        raise HTTPException(409, "Invalid audiobook archive") from None
    except FileExistsError:
        raise HTTPException(409, "Export destination already exists") from None
    except (OSError, storage.StorageError):
        raise HTTPException(503, "Export filesystem error") from None
    finally:
        if stage is not None:
            shutil.rmtree(stage, ignore_errors=True)
