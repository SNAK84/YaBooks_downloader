"""Selectable directories under explicitly mounted container roots."""
import errno
import os
import re
import shutil
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path, PurePosixPath
from typing import Literal
from pydantic import BaseModel, Field, model_validator
from server import export_naming

ROOT=Path("/storage")
EXPORT_ROOT=Path("/bookorbit-drop")
RESULT_FIELDS=("work","books","audio","comics")
EXPORT_FIELDS=("export","export_audio")
FIELDS=RESULT_FIELDS+EXPORT_FIELDS
DATA_ROOTS=("/data/results","/data/work")
PROTECTED_TOP={"app","data","dev","proc","sys","etc","run","tmp","usr","bin","sbin",
               "lib","lib64","lib32","libx32","root","home","boot","var"}


def valid_path(value):
    return (isinstance(value,str) and 1<=len(value)<=512 and value.startswith("/")
            and value==str(PurePosixPath(value)) and not value.startswith("//")
            and "\\" not in value and not any(ord(ch)<32 or ord(ch)==127 for ch in value)
            and not any(part.startswith(".") for part in PurePosixPath(value).parts[1:]))


def within(value,root):
    return value==root or value.startswith(root+"/")


def mounted_roots():
    """Discover explicit Linux directory mounts outside service/system paths."""
    result={"/storage":ROOT,"/bookorbit-drop":EXPORT_ROOT}
    try:
        lines=Path("/proc/self/mountinfo").read_text(encoding="utf-8").splitlines()
    except OSError:
        return result
    for line in lines:
        fields=line.split()
        if len(fields)<7:
            continue
        target=re.sub(r"\\([0-7]{3})",lambda m:chr(int(m[1],8)),fields[4])
        if not valid_path(target) or target=="/":
            continue
        if PurePosixPath(target).parts[1] in PROTECTED_TOP:
            continue
        if any(within(target,root) for root in ("/storage","/bookorbit-drop")):
            continue
        path=Path(target)
        if path.is_dir() and not any(p.is_symlink() for p in (path,*path.parents)):
            result[target]=path
    return result


def allowed_path(value):
    return valid_path(value) and any(within(value,root) for root in (*DATA_ROOTS,*mounted_roots()))



class StorageError(Exception):
    pass


class StorageSettings(BaseModel):
    work:str=Field(default="/data/results",min_length=1,max_length=512)
    books:str=Field(default="/data/results",min_length=1,max_length=512)
    audio:str=Field(default="/data/results",min_length=1,max_length=512)
    comics:str=Field(default="/data/results",min_length=1,max_length=512)
    export:str=Field(default="",max_length=512)
    export_audio:str=Field(default="",max_length=512)
    export_layout:Literal["flat","author_book","author_series_book"]="flat"
    export_audio_layout:Literal["flat","author_book","author_series_book"]="author_series_book"
    export_template:str=Field(default="",max_length=512)
    export_audio_template:str=Field(default="",max_length=512)

    @model_validator(mode="after")
    def check_paths(self):
        for template in (self.export_template,self.export_audio_template):
            if template:
                export_naming.validate(template)
        for key in FIELDS:
            value=getattr(self,key)
            if key in EXPORT_FIELDS and not value:
                continue
            if not allowed_path(value):
                raise ValueError("Directory outside permitted storage roots")
        for role in EXPORT_FIELDS:
            if not getattr(self,role):
                continue
            dest=PurePosixPath(getattr(self,role))
            for key in RESULT_FIELDS:
                if not getattr(self,key):
                    continue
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
    value=value or "/data/results"
    if not valid_path(value):
        raise StorageError("storage_invalid_path")
    if any(within(value,key) for key in DATA_ROOTS):
        root=Path(db_path).parent
        parts=PurePosixPath(value).relative_to("/data").parts
    else:
        roots=mounted_roots()
        matching=[key for key in roots if within(value,key)]
        if not matching:
            raise StorageError("storage_invalid_path")
        key=max(matching,key=len)
        root=roots[key]
        parts=PurePosixPath(value).relative_to(key).parts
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


def root_paths():
    return ["/storage","/bookorbit-drop",*DATA_ROOTS,
            *sorted(key for key in mounted_roots() if key not in ("/storage","/bookorbit-drop"))]


def choices(db_path):
    result=[]
    todo=[(key,0) for key in root_paths()]
    while todo and len(result)<200:
        value,depth=todo.pop(0)
        item=folder_item(db_path,value)
        if not item["exists"] and value not in DATA_ROOTS:
            continue
        result.append(value)
        if not item["expandable"] or depth>=3:
            continue
        try:
            with os.scandir(directory(db_path,value)) as entries:
                for n,entry in enumerate(entries):
                    if n>=10000 or len(todo)>=200:
                        break
                    child=value+"/"+entry.name
                    if valid_path(child) and entry.is_dir(follow_symlinks=False):
                        todo.append((child,depth+1))
        except (OSError,StorageError):
            continue
    return sorted(result)


def browser_path(value, role):
    if role not in FIELDS or not valid_path(value):
        raise StorageError("storage_invalid_path")
    if value=="/":
        return value
    if not allowed_path(value):
        raise StorageError("storage_invalid_path")
    return value


def folder_item(db_path,value):
    try:
        p=directory(db_path,value)
        exists=p.is_dir()
        writable=os.access(p,os.W_OK|os.X_OK) if exists else (
            value in DATA_ROOTS and not p.exists() and os.access(p.parent,os.W_OK|os.X_OK))
        return {"path":value,"name":value.rsplit("/",1)[-1],
                "exists":exists,"writable":bool(writable),"expandable":exists}
    except (StorageError,OSError):
        return {"path":value,"name":value.rsplit("/",1)[-1],"exists":False,"writable":False,"expandable":False}


def browse(db_path,value,role):
    value=browser_path(value,role)
    if value=="/":
        roots=root_paths()
        items=[folder_item(db_path,p) for p in roots]
        items=[i for i in items if i["exists"] or i["path"].startswith("/data/")]
        return {"path":"/","parent":None,"items":items,"writable":False,"can_create":False,"truncated":False}
    current=folder_item(db_path,value)
    if not current["exists"] and not (value in DATA_ROOTS and current["writable"]):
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
    parent="/" if value in root_paths() else str(PurePosixPath(value).parent)
    return {"path":value,"parent":parent,"items":sorted(items,key=lambda i:i["name"].casefold()),
            "writable":current["writable"],"can_create":current["writable"] and current["expandable"],"truncated":truncated}


class FolderCreate(BaseModel):
    path:str=Field(max_length=512)
    name:str=Field(min_length=1,max_length=255)
    role:str=Field(max_length=16)


def create_folder(db_path,request):
    parent=browser_path(request.path,request.role)
    name=request.name
    if parent=="/":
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
