"""Private per-job cache of completely downloaded audio chapters."""
import hashlib
import json
import os
import re
import shutil
import stat
from pathlib import Path
from uuid import UUID

ENV="YABOOKS_RESUME_DIR"


def eligible(job):
    return job["provider"]=="yandex" and job["format"] in ("mp3","m4a","m4b") and not job.get("source_job_id")


def cache_path(part):
    part=Path(part)
    if part.suffix!=".part" or str(UUID(part.stem))!=part.stem:
        raise ValueError("Invalid cache job ID")
    return part.parent/(".resume-"+part.stem)


def private_dir(path,create=False):
    if create:
        path.mkdir(mode=0o700,exist_ok=True)
    st=path.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid!=os.geteuid() or st.st_mode&0o077:
        raise OSError("Unsafe resume directory")
    return path


def remove(part):
    root=cache_path(part)
    if root.is_symlink():
        raise OSError("Unsafe resume directory")
    if root.exists():
        private_dir(root)
        shutil.rmtree(root)


def cleanup_job(db_path,job):
    from server import storage
    if not eligible(job) or not job.get("work_dir"):
        return True
    try:
        remove(storage.work_file(db_path,job))
        return True
    except (OSError,ValueError,storage.StorageError):
        return False


def prepare(part):
    root=private_dir(cache_path(part),True)
    attempt=root/"attempt"
    if attempt.is_symlink():
        raise OSError("Unsafe resume directory")
    if attempt.exists():
        private_dir(attempt)
        shutil.rmtree(attempt)
    private_dir(attempt,True)
    private_dir(root/"chapters",True)
    return root,attempt


def identity(url,quality,token,n,title,link):
    # Bind to the exact offered URL and current credential without storing either.
    value=json.dumps([url,quality,token or "",n,title,link],ensure_ascii=True,separators=(",",":"))
    return hashlib.sha256(value.encode()).hexdigest()


def digest(path):
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as f:
        st=os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise OSError("Not a regular chapter")
        result=hashlib.sha256()
        while chunk:=f.read(1024*1024):
            result.update(chunk)
        return st.st_size,result.hexdigest()


class Cache:
    def __init__(self,root):
        self.root=private_dir(Path(root))

    def paths(self,n,ext):
        if type(n) is not int or not 1<=n<=10000 or not re.fullmatch(r"\.[a-z0-9]{1,8}",ext):
            raise ValueError("Invalid chapter")
        return self.root/(str(n)+ext),self.root/(str(n)+".json")

    def get(self,n,ext,key):
        path,record=self.paths(n,ext)
        try:
            fd=os.open(record,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
            with os.fdopen(fd,"rb") as f:
                if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                    return None
                raw=f.read(4097)
            if len(raw)>4096:
                return None
            meta=json.loads(raw)
            if not isinstance(meta,dict) or meta.get("identity")!=key:
                return None
            size,sha=digest(path)
            if size>0 and size==meta.get("size") and sha==meta.get("sha256"):
                return path,size
        except (OSError,ValueError,TypeError):
            pass
        return None

    def begin(self,n,ext):
        path,record=self.paths(n,ext)
        record.unlink(missing_ok=True)
        for previous in self.root.glob(str(n)+".*"):
            if previous.is_file() or previous.is_symlink():
                previous.unlink()
        return path.with_suffix(path.suffix+".part")

    def commit(self,n,ext,key,temp,size):
        path,record=self.paths(n,ext)
        actual,sha=digest(temp)
        if actual!=size or actual<=0:
            raise OSError("Incomplete chapter")
        with temp.open("rb") as f:
            os.fsync(f.fileno())
        os.replace(temp,path)
        marker=record.with_suffix(".tmp")
        marker.unlink(missing_ok=True)
        with marker.open("x",encoding="utf-8") as f:
            json.dump({"identity":key,"size":size,"sha256":sha},f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(marker,record)
        return path
