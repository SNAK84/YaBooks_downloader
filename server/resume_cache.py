"""Private per-job cache of completely downloaded audio chapters."""
import hashlib
import json
import os
import re
import shutil
import stat
from pathlib import Path
from uuid import UUID
from urllib.parse import urlsplit, parse_qsl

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


def legacy_identity(url,quality,token,n,title,link):
    value=json.dumps([url,quality,token or "",n,title,link],ensure_ascii=True,separators=(",",":"))
    return hashlib.sha256(value.encode()).hexdigest()


# Known signing/authorization fields are not media variant identifiers.
# Keep all unknown query fields (including bitrate, version, etc.).
VOLATILE=frozenset(("sig","sign","signature","expires","expiration","exp","token",
                    "access_token","auth_token","auth-token","policy","key-pair-id",
                    "hdnea","hdnts","timestamp"))


def previous_identity(url,quality,token,n,title,link):
    p=urlsplit(link)
    query=sorted((key,value) for key,value in parse_qsl(p.query,keep_blank_values=True)
                 if key.lower() not in VOLATILE and not key.lower().startswith(("x-amz-","x-goog-")))
    # A fresh authorized listing is mandatory before lookup. The URL actually
    # used for any network download is untouched, including its signature.
    value=json.dumps(["v2",url,quality,token or "",n,title,p.scheme,p.hostname,
                      p.port or 443,p.path,query],ensure_ascii=True,separators=(",",":"))
    return hashlib.sha256(value.encode()).hexdigest()


def identity(url,quality,token,n,title,link,variant=None):
    """Recognize the observed Bookmate CDN signed-path layout narrowly.

    Keep the actual source tier, account, chapter and all other path/query
    components. Never modify the URL used for an authorized transfer.
    Unknown hosts/layouts retain the full previous identity.
    """
    p=urlsplit(link)
    parts=p.path.split("/")
    if (p.scheme!="https" or p.hostname!="audio.bookmate.ru"
            or p.port not in (None,443)
            or len(parts)!=8
            or [len(s) for s in parts[:5]+parts[6:]]!=[0,2,5,1,12,12,8]
            # The signed segment varies in both value and length (188/191
            # observed on NAS). Bound the heuristic to this CDN/layout.
            or not 128<=len(parts[5])<=512
            or not parts[-1].lower().endswith((".m4a",".mp3"))
            or variant not in ("export","direct","max_bit_rate","min_bit_rate")):
        return previous_identity(url,quality,token,n,title,link)
    parts[5]="<renewed-path-component>"
    query=sorted((key,value) for key,value in parse_qsl(p.query,keep_blank_values=True)
                 if key.lower() not in VOLATILE and not key.lower().startswith(("x-amz-","x-goog-")))
    value=json.dumps(["v3",url,quality,token or "",n,title,variant,p.scheme,p.hostname,
                      p.port or 443,parts,query],ensure_ascii=True,separators=(",",":"))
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

    def get(self,n,ext,key,legacy_key=None,previous_key=None):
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
            if not isinstance(meta,dict) or meta.get("identity") not in (key,legacy_key,previous_key) or not meta.get("identity"):
                return None
            size,sha=digest(path)
            if size>0 and size==meta.get("size") and sha==meta.get("sha256"):
                if meta["identity"]!=key:
                    self.write_record(record,key,size,sha)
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
        self.write_record(record,key,size,sha)
        return path

    @staticmethod
    def write_record(record,key,size,sha):
        marker=record.with_suffix(".tmp")
        marker.unlink(missing_ok=True)
        with marker.open("x",encoding="utf-8") as f:
            json.dump({"identity":key,"size":size,"sha256":sha},f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(marker,record)
