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
RESULT_FIELDS=("work","books","audio","comics")
EXPORT_FIELDS=("export","export_audio")
FIELDS=RESULT_FIELDS+EXPORT_FIELDS


class StorageError(Exception):
    pass


class StorageSettings(BaseModel):
    work:str=Field(default="/data/results",min_length=1,max_length=512)
    books:str=Field(default="/data/results",min_length=1,max_length=512)
    audio:str=Field(default="/data/results",min_length=1,max_length=512)
    comics:str=Field(default="/data/results",min_length=1,max_length=512)
    export:str=Field(default="",max_length=512)
    export_audio:str=Field(default="",max_length=512)

    @model_validator(mode="after")
    def check_paths(self):
        for key in FIELDS:
            value=getattr(self,key)
            if key in EXPORT_FIELDS and not value:
                continue
            if (not value.startswith("/") or value!=str(PurePosixPath(value))
                    or ".." in PurePosixPath(value).parts or "\\" in value
                    or any(ord(ch)<32 or ord(ch)==127 for ch in value)):
                raise ValueError("Invalid directory")
            if value not in ("/data/results","/data/work","/bookorbit-drop","/storage") and not value.startswith("/storage/"):
                raise ValueError("Directory outside permitted roots")
            if (key!="export" and value=="/bookorbit-drop") or (key in EXPORT_FIELDS and value in ("/data/results","/data/work")):
                raise ValueError("Invalid directory purpose")
        for role in EXPORT_FIELDS:
            if not getattr(self,role):
                continue
            dest=PurePosixPath(getattr(self,role))
            for key in FIELDS:
                if key==role or not getattr(self,key):
                    continue
                other=PurePosixPath(getattr(self,key))
                if dest==other or dest in other.parents or other in dest.parents:
                    raise ValueError("Export must be separate from downloads, results and other exports")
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


def browser_path(value, role):
    if role not in FIELDS or not isinstance(value,str) or not 1<=len(value)<=512:
        raise StorageError("storage_invalid_path")
    if (not value.startswith("/") or value!=str(PurePosixPath(value)) or
            ".." in PurePosixPath(value).parts or "\\" in value or
            any(ord(ch)<32 or ord(ch)==127 for ch in value)):
        raise StorageError("storage_invalid_path")
    if value=="/":
        return value
    allowed=value=="/storage" or value.startswith("/storage/")
    if role=="export":
        allowed=allowed or value=="/bookorbit-drop"
    elif role in RESULT_FIELDS:
        allowed=allowed or value in ("/data/results","/data/work")
    if not allowed or any(part.startswith(".") for part in PurePosixPath(value).parts[1:]):
        raise StorageError("storage_invalid_path")
    return value


def folder_item(db_path,value):
    try:
        p=directory(db_path,value)
        exists=p.is_dir()
        writable=os.access(p,os.W_OK|os.X_OK) if exists else (
            value in ("/data/results","/data/work") and not p.exists() and os.access(p.parent,os.W_OK|os.X_OK))
        return {"path":value,"name":value.rsplit("/",1)[-1],
                "exists":exists,"writable":bool(writable),"expandable":exists and (value=="/storage" or value.startswith("/storage/"))}
    except (StorageError,OSError):
        return {"path":value,"name":value.rsplit("/",1)[-1],"exists":False,"writable":False,"expandable":False}


def browse(db_path,value,role):
    value=browser_path(value,role)
    if value=="/":
        roots=["/storage"]+(["/bookorbit-drop"] if role=="export" else ["/data/results","/data/work"] if role in RESULT_FIELDS else [])
        items=[folder_item(db_path,p) for p in roots]
        items=[i for i in items if i["exists"] or i["path"].startswith("/data/")]
        return {"path":"/","parent":None,"items":items,"writable":False,"can_create":False,"truncated":False}
    current=folder_item(db_path,value)
    if not current["exists"] and not (value in ("/data/results","/data/work") and current["writable"]):
        raise StorageError("storage_unavailable")
    items=[]
    truncated=False
    if current["expandable"]:
        p=directory(db_path,value)
        try:
            with os.scandir(p) as entries:
                for n,entry in enumerate(entries):
                    if n>=10000 or len(items)>=500:
                        truncated=True
                        break
                    if entry.name.startswith(".") or not entry.is_dir(follow_symlinks=False):
                        continue
                    child=value+"/"+entry.name
                    try:
                        browser_path(child,role)
                    except StorageError:
                        continue
                    items.append(folder_item(db_path,child))
        except OSError:
            raise StorageError("storage_unavailable") from None
    parent=str(PurePosixPath(value).parent) if value.startswith("/storage/") else "/"
    return {"path":value,"parent":parent,"items":sorted(items,key=lambda i:i["name"].casefold()),
            "writable":current["writable"],"can_create":current["writable"] and current["expandable"],"truncated":truncated}


class FolderCreate(BaseModel):
    path:str=Field(max_length=512)
    name:str=Field(min_length=1,max_length=255)
    role:str=Field(max_length=16)


def create_folder(db_path,request):
    parent=browser_path(request.path,request.role)
    name=request.name
    if parent!="/storage" and not parent.startswith("/storage/"):
        raise StorageError("storage_invalid_path")
    if (name!=name.strip() or name.startswith(".") or "/" in name or "\\" in name
            or any(ord(ch)<32 or ord(ch)==127 for ch in name) or len(name.encode("utf-8"))>255):
        raise StorageError("storage_invalid_path")
    child=browser_path(parent+"/"+name,request.role)
    p=directory(db_path,parent,required=True)
    # Never create through a final symlink or replace a pre-existing item.
    try:
        (p/name).mkdir(mode=0o770)
    except FileExistsError:
        raise StorageError("storage_folder_exists") from None
    except OSError:
        raise StorageError("storage_unavailable") from None
    return browse(db_path,child,request.role)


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
