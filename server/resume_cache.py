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
RENDER_ENV="YABOOKS_RENDER_CACHE_DIR"


def eligible(job):
    return job["provider"]=="yandex" and not job.get("source_job_id") and (job["format"] in ("mp3","m4a","m4b") or (job["format"]=="epub" and urlsplit(job.get("source_url","")).path.startswith("/serials/")))


def persistent_job(job):
    return eligible(job) or (bool(job.get("source_job_id")) and job["format"] in ("mp3","m4a","m4b"))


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
    if not persistent_job(job) or not job.get("work_dir"):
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


def read_record(path):
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            raise OSError("Not a regular record")
        raw=f.read(4097)
    if len(raw)>4096:
        raise ValueError("Oversized record")
    value=json.loads(raw)
    if not isinstance(value,dict):
        raise ValueError("Invalid record")
    return value


def saved_progress(part,rendered=False):
    """Read display-only cache statistics; never trust them for reuse.

    Do not hash large audio files during dashboard polling. Full identity
    and SHA-256 verification still takes place on actual resume.
    """
    try:
        root=private_dir(cache_path(part))
        chapters=private_dir(root/("rendered" if rendered else "chapters"))
    except (OSError,ValueError):
        return None
    count=None
    try:
        value=read_record(chapters/"listing").get("chapters_total")
        if type(value) is int and 1<=value<=10000:
            count=value
    except (OSError,ValueError,TypeError):
        pass
    done=0
    size=0
    for marker in chapters.glob("*.json"):
        if not re.fullmatch(r"[1-9][0-9]{0,4}",marker.stem):
            continue
        n=int(marker.stem)
        if n>10000 or (count is not None and n>count):
            continue
        try:
            meta=read_record(marker)
            expected=meta.get("size")
            if (type(expected) is not int or expected<=0
                    or not isinstance(meta.get("identity"),str)
                    or not re.fullmatch(r"[0-9a-f]{64}",meta["identity"])
                    or not isinstance(meta.get("sha256"),str)
                    or not re.fullmatch(r"[0-9a-f]{64}",meta["sha256"])):
                continue
            candidates=[]
            for ext in (".m4a",".mp3",".epub"):
                try:
                    st=(chapters/(marker.stem+ext)).lstat()
                    if stat.S_ISREG(st.st_mode) and st.st_size==expected:
                        candidates.append(st.st_size)
                except OSError:
                    pass
            if len(candidates)==1:
                done+=1
                size+=candidates[0]
        except (OSError,ValueError,TypeError):
            continue
    result={"stage":"processing" if rendered else "downloading","chapters_done":done,"bytes_done":size,"saved_only":True}
    if count is not None:
        result["chapters_total"]=count
    return result


def strong_etag(value):
    return isinstance(value,str) and bool(re.fullmatch(r'"[!#-~]{1,250}"',value))


def partial_record(path):
    return path.with_suffix(".checkpoint")


def discard_partial(path):
    partial_record(path).unlink(missing_ok=True)
    path.unlink(missing_ok=True)


def checkpoint(path,key,resource,etag,total,size,sha):
    marker=partial_record(path)
    temp=marker.with_suffix(".checkpoint.tmp")
    temp.unlink(missing_ok=True)
    with temp.open("x",encoding="utf-8") as f:
        json.dump({"identity":key,"resource":resource,"etag":etag,"total":total,
                   "size":size,"sha256":sha},f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp,marker)


def recover_partial(path,key,limit):
    """Return a verified prefix, truncating only uncheckpointed bytes."""
    try:
        meta=read_record(partial_record(path))
        size,total=meta.get("size"),meta.get("total")
        if (meta.get("identity")!=key or not key or not strong_etag(meta.get("etag"))
                or not re.fullmatch(r"[0-9a-f]{64}",str(meta.get("resource","")))
                or type(size) is not int or type(total) is not int or not 0<size<total<=limit):
            raise ValueError("Invalid checkpoint")
        h=hashlib.sha256()
        fd=os.open(path,os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,"r+b") as f:
            st=os.fstat(f.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_size<size or st.st_size>total:
                raise ValueError("Invalid partial file")
            remaining=size
            while remaining:
                chunk=f.read(min(remaining,1024*1024))
                if not chunk:
                    raise ValueError("Incomplete checkpoint")
                h.update(chunk)
                remaining-=len(chunk)
            if h.hexdigest()!=meta.get("sha256"):
                raise ValueError("Damaged checkpoint")
            f.truncate(size)
        return meta,h
    except (OSError,ValueError,TypeError):
        discard_partial(path)
        return None,None


class Cache:
    def __init__(self,root):
        self.root=private_dir(Path(root))

    def record_total(self,count):
        if type(count) is not int or not 1<=count<=10000:
            raise ValueError("Invalid chapter count")
        # No URL, token or title; survives attempt cleanup and Docker restart.
        target=self.root/"listing"
        temp=self.root/"listing.tmp"
        temp.unlink(missing_ok=True)
        with temp.open("x",encoding="utf-8") as f:
            json.dump({"chapters_total":count},f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp,target)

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

    def download_path(self,n,ext):
        path,record=self.paths(n,ext)
        partial=path.with_suffix(path.suffix+".part")
        marker=partial_record(partial)
        for previous in self.root.glob(str(n)+".*"):
            if previous not in (partial,marker) and (previous.is_file() or previous.is_symlink()):
                previous.unlink()
        return partial

    def commit(self,n,ext,key,temp,size,*,etag=None):
        path,record=self.paths(n,ext)
        actual,sha=digest(temp)
        if actual!=size or actual<=0:
            raise OSError("Incomplete chapter")
        with temp.open("rb") as f:
            os.fsync(f.fileno())
        os.replace(temp,path)
        self.write_record(record,key,size,sha,etag=etag)
        partial_record(temp).unlink(missing_ok=True)
        return path

    @staticmethod
    def write_record(record,key,size,sha,*,etag=None):
        marker=record.with_suffix(".tmp")
        marker.unlink(missing_ok=True)
        with marker.open("x",encoding="utf-8") as f:
            data={"identity":key,"size":size,"sha256":sha}
            if etag is not None:
                data["etag"]=etag
            json.dump(data,f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(marker,record)
