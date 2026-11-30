"""Selectable directories under explicitly mounted container roots."""
import errno
import os
import shutil
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path, PurePosixPath
from pydantic import BaseModel, Field, model_validator

ROOT=Path("/storage")
EXPORT_ROOT=Path("/bookorbit-drop")
FIELDS=("work","books","audio","comics","export")


class StorageError(Exception):
    pass


class StorageSettings(BaseModel):
    work:str=Field(default="/data/results",min_length=1,max_length=512)
    books:str=Field(default="/data/results",min_length=1,max_length=512)
    audio:str=Field(default="/data/results",min_length=1,max_length=512)
    comics:str=Field(default="/data/results",min_length=1,max_length=512)
    export:str=Field(default="",max_length=512)

    @model_validator(mode="after")
    def check_paths(self):
        for key in FIELDS:
            value=getattr(self,key)
            if key=="export" and not value:
                continue
            if (not value.startswith("/") or value!=str(PurePosixPath(value))
                    or ".." in PurePosixPath(value).parts or "\\" in value
                    or any(ord(ch)<32 or ord(ch)==127 for ch in value)):
                raise ValueError("Invalid directory")
            if value not in ("/data/results","/data/work","/bookorbit-drop","/storage") and not value.startswith("/storage/"):
                raise ValueError("Directory outside permitted roots")
            if (key!="export" and value=="/bookorbit-drop") or (key=="export" and value in ("/data/results","/data/work")):
                raise ValueError("Invalid directory purpose")
        if self.export:
            dest=PurePosixPath(self.export)
            for key in FIELDS[:-1]:
                other=PurePosixPath(getattr(self,key))
                if dest==other or dest in other.parents or other in dest.parents:
                    raise ValueError("Export must be separate from downloads and results")
        return self

    def result_for(self,fmt):
        return self.books if fmt=="epub" else self.comics if fmt=="cbz" else self.audio


def defaults():
    return StorageSettings(export="/bookorbit-drop" if os.environ.get("YABOOKS_EXPORT_ENABLED","0")=="1" else "")


def load_db(db):
    row=db.execute("SELECT value FROM metadata WHERE key='storage_settings'").fetchone()
    return StorageSettings.model_validate_json(row[0]) if row else defaults()


def load(db_path):
    with closing(sqlite3.connect(db_path,timeout=5)) as db:
        return load_db(db)


def directory(db_path,value,*,create=False,required=False):
    """Map a container path to the configured mount; reject symlink components."""
    if value in ("","/data/results","/data/work"):
        root=Path(db_path).parent
        parts=("work",) if value=="/data/work" else ("results",)
    elif value=="/bookorbit-drop":
        root=EXPORT_ROOT
        parts=()
    elif value=="/storage" or value.startswith("/storage/"):
        root=ROOT
        parts=PurePosixPath(value).relative_to("/storage").parts
    else:
        raise StorageError("storage_invalid_path")
    if any(part in ("..",".","") for part in parts) or root.is_symlink() or not root.is_dir():
        raise StorageError("storage_unavailable")
    current=root
    for part in parts:
        current=current/part
        if current.is_symlink():
            raise StorageError("storage_invalid_path")
        if create:
            try:
                current.mkdir(mode=0o770,exist_ok=True)
            except OSError:
                raise StorageError("storage_unavailable") from None
        if current.exists() and not current.is_dir():
            raise StorageError("storage_invalid_path")
    if required and (not current.is_dir() or not os.access(current,os.W_OK|os.X_OK)):
        raise StorageError("storage_unavailable")
    return current


def save(db_path,settings):
    for key in FIELDS:
        value=getattr(settings,key)
        if value:
            directory(db_path,value,create=True,required=True)
    with closing(sqlite3.connect(db_path,timeout=5)) as db,db:
        db.execute("INSERT OR REPLACE INTO metadata VALUES (?,?)",("storage_settings",settings.model_dump_json()))
    return settings


def choices(db_path):
    result=["/data/results","/data/work"]
    if EXPORT_ROOT.is_dir() and not EXPORT_ROOT.is_symlink():
        result.append("/bookorbit-drop")
    if ROOT.is_dir() and not ROOT.is_symlink():
        result.append("/storage")
        todo=[(ROOT,0)]
        while todo and len(result)<200:
            parent,depth=todo.pop(0)
            try:
                with os.scandir(parent) as entries:
                    for entry in entries:
                        if len(result)>=200:
                            break
                        if entry.name.startswith(".") or not entry.is_dir(follow_symlinks=False):
                            continue
                        child=Path(entry.path)
                        result.append("/storage/"+child.relative_to(ROOT).as_posix())
                        if depth<2:
                            todo.append((child,depth+1))
            except OSError:
                continue
    return sorted(result)


def result_file(db_path,job):
    from server import metadata
    return directory(db_path,job.get("result_dir",""))/(job["id"]+"."+metadata.artifact_suffix(job["format"]))


def work_file(db_path,job):
    return directory(db_path,job.get("work_dir",""))/(job["id"]+".part")


def publish(part,final,check):
    """Atomic final publication; stage on destination for cross-device moves."""
    check()
    try:
        os.replace(part,final)
        return
    except OSError as exc:
        if exc.errno!=errno.EXDEV:
            raise
    temp=None
    try:
        if shutil.disk_usage(final.parent).free<part.stat().st_size:
            raise StorageError("storage_disk_space")
        with part.open("rb") as src,tempfile.NamedTemporaryFile(dir=final.parent,prefix=".publish-",suffix=".part",delete=False) as out:
            temp=Path(out.name)
            while chunk:=src.read(1024*1024):
                check()
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
        check()
        if temp.stat().st_size!=part.stat().st_size:
            raise StorageError("storage_copy_failed")
        os.replace(temp,final)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
