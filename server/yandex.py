"""Adapter for authorized, unencrypted exports using the server HTTP client.

No interactive authentication, no DRM removal, no retry on access denial.
"""
import asyncio
import json
import threading
import os
import re
import stat
import sys
import tempfile
import subprocess
import signal
import time
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit, urljoin, parse_qs
from server import progress, audio_limits, resume_cache
from contextlib import nullcontext

TOKEN = Path(os.environ.get("YABOOKS_DATA_DIR","/data")) / "secrets" / "yandex" / "token.txt"
MAX_BYTES = 100 * 1024 * 1024
MAX_METADATA = 1024 * 1024
# Only fixed error codes cross the child process boundary; never log response bodies.
EXIT_ERRORS = {
    2:"yandex_not_configured",3:"yandex_access_denied",4:"yandex_network_error",
    5:"yandex_invalid_file",6:"yandex_http_redirect",7:"invalid_archive",
    8:"invalid_epub",9:"encrypted_epub_unsupported",10:"unsafe_archive",
    11:"archive_limit",12:"yandex_empty_file",13:"file_too_large",
    14:"encrypted_archive_unsupported",15:"yandex_rate_limit",
    16:"epub_missing_container",17:"epub_missing_mimetype",18:"epub_wrong_mimetype",19:"epub_invalid_package",
    20:"epub_cover_unreadable",21:"epub_preparation_failed",
    22:"invalid_cbz",23:"comic_export_unavailable",24:"comic_export_host_not_allowed",
    25:"audio_export_unavailable",26:"audio_incomplete",27:"audio_processing_failed",28:"audio_invalid_input",29:"audio_duration_mismatch",30:"audio_size_limit",
    31:"audio_access_denied",32:"audio_availability_unknown",33:"yandex_auth_required",34:"yandex_forbidden",35:"yandex_book_not_found",
    54:"serial_cache_unavailable",48:"serial_export_not_supported",49:"serial_episode_denied",50:"serial_incomplete",51:"serial_episodes_unavailable",52:"serial_episode_invalid",53:"serial_merge_failed",
    36:"audio_stream_only",37:"audio_file_origin_unsupported",38:"audio_offline_unavailable",39:"audio_file_incomplete",40:"non_public_address",41:"dns_failed",42:"tls_failed",43:"audio_disk_space",44:"audio_chapter_limit",45:"audio_output_limit",46:"audio_source_limit",47:"audio_cache_unavailable",
}
VALIDATION_EXIT = {value:code for code,value in EXIT_ERRORS.items()}
TOKEN_LOCK = threading.RLock()


class AdapterError(Exception):
    pass


def slug_id(value):
    candidate=value.rsplit("-",1)[-1]
    return candidate if "-" in value and 6<=len(candidate)<=12 else value


def reference(url):
    try:
        u = urlsplit(url)
        if u.scheme != "https" or u.hostname != "books.yandex.ru" or u.port not in (None,443) or u.username or u.password or u.query or u.fragment:
            raise ValueError()
        match = re.fullmatch(r"/(?:books|comicbooks|audiobooks|serials)/([a-zA-Z0-9_-]{1,160})/?", u.path)
        if not match:
            raise ValueError()
        value = match.group(1)
        return slug_id(value)
    except ValueError:
        raise AdapterError("yandex_invalid_reference") from None


def source_format(url):
    reference(url)
    path=urlsplit(url).path
    return "audio" if path.startswith("/audiobooks/") else "cbz" if path.startswith("/comicbooks/") else "epub"


def accepts_format(url,fmt):
    kind=source_format(url)
    return fmt in ("m4a","mp3","m4b") if kind=="audio" else kind==fmt


def enabled():
    return os.environ.get("YABOOKS_YANDEX_ENABLED","0")=="1"


def valid_token(token):
    return isinstance(token,str) and 0 < len(token) <= 4096 and all(33 <= ord(c) <= 126 for c in token)


def read_token():
    with TOKEN_LOCK:
        try:
            fd=os.open(TOKEN,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
            with os.fdopen(fd,"rb") as f:
                st=os.fstat(f.fileno())
                if not stat.S_ISREG(st.st_mode) or st.st_mode & 0o077 or st.st_uid!=os.geteuid() or not 0<st.st_size<=4096:
                    raise AdapterError("yandex_not_configured")
                token=f.read(4097).decode("ascii").strip()
            if not valid_token(token):
                raise AdapterError("yandex_not_configured")
            return token
        except (OSError,UnicodeError):
            raise AdapterError("yandex_not_configured") from None


def configured():
    try:
        read_token()
        return True
    except AdapterError:
        return False


def save_token(token):
    if not valid_token(token):
        raise AdapterError("yandex_invalid_token")
    with TOKEN_LOCK:
        temp=None
        try:
            TOKEN.parent.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
            TOKEN.parent.mkdir(mode=0o700,exist_ok=True)
            for folder in (TOKEN.parent.parent,TOKEN.parent):
                st=folder.lstat()
                if not stat.S_ISDIR(st.st_mode) or st.st_uid!=os.geteuid() or st.st_mode & 0o077:
                    raise AdapterError("yandex_token_storage")
            with tempfile.NamedTemporaryFile(dir=TOKEN.parent,prefix=".token-",delete=False) as f:
                temp=Path(f.name)
                os.fchmod(f.fileno(),0o600)
                f.write(token.encode("ascii"))
                f.flush()
                os.fsync(f.fileno())
            os.replace(temp,TOKEN)
        except OSError:
            raise AdapterError("yandex_token_storage") from None
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)


def remove_token():
    with TOKEN_LOCK:
        try:
            TOKEN.unlink(missing_ok=True)
        except OSError:
            raise AdapterError("yandex_token_storage") from None


def audio_export_status(book):
    """Classify metadata without mistaking a missing export field for denial."""
    if not isinstance(book,dict):
        return "audio_availability_unknown"
    if book.get("can_be_read") is False or book.get("can_be_listened") is False:
        return "audio_access_denied"
    export=book.get("export")
    if isinstance(export,dict) and export.get("allowed") is False:
        return "audio_access_denied"
    if not isinstance(export,dict) or export.get("allowed") is not True:
        if book.get("can_be_read") is not True and book.get("can_be_listened") is not True:
            return "audio_availability_unknown"
        return "audio_playlist_required"
    if not isinstance(export.get("chapters"),list) or not export["chapters"]:
        return "audio_incomplete"
    return "ready"


def inspection_reference(url):
    """Recognize serial and reader URLs for metadata only; never authorize a job."""
    try:
        u=urlsplit(url)
        if (u.scheme!="https" or u.hostname!="books.yandex.ru" or u.port not in (None,443)
                or u.username or u.password or u.fragment):
            raise ValueError()
        m=re.fullmatch(r"/(serials|reader)/([A-Za-z0-9_-]{1,160})/?",u.path)
        if not m:
            reference(url)
            return url,False,False
        kind,uid=m.groups()
        if kind=="serials":
            if u.query:
                raise ValueError()
            serial=True
        else:
            q=parse_qs(u.query,keep_blank_values=True,strict_parsing=True,max_num_fields=3)
            if q.get("resource") not in (["book"],["serial"]):
                raise ValueError()
            serial=q["resource"]==["serial"]
            if serial:
                if set(q)-{"resource","episode","episode_uuid"}:
                    raise ValueError()
                if "episode" in q and (len(q["episode"])!=1 or not re.fullmatch(r"[1-9][0-9]{0,5}",q["episode"][0])):
                    raise ValueError()
                if "episode_uuid" in q and (len(q["episode_uuid"])!=1 or not re.fullmatch(r"[A-Za-z0-9_-]{1,160}",q["episode_uuid"][0])):
                    raise ValueError()
            elif set(q)!={"resource"}:
                raise ValueError()
        return "https://books.yandex.ru/books/"+slug_id(uid),serial,True
    except ValueError:
        raise AdapterError("yandex_invalid_reference") from None


def inspect_serial_episodes(uid, total, token, transport=None):
    """Bounded read-only catalogue lookup; no episode content requests."""
    import httpx
    from server.metadata import clean
    if type(total) is not int or not 0<=total<=200:
        raise AdapterError("serial_episodes_unavailable")
    if total==0:
        return []
    items=[]
    seen=set()
    positions=set()
    with httpx.Client(timeout=httpx.Timeout(15,connect=5),follow_redirects=False,
                      trust_env=False,transport=transport,
                      headers={"auth-token":token,"User-Agent":"YaBooks-Server/2","Accept":"application/json"}) as client:
        for page in range(1,5):
            with client.stream("GET",API_ROOT+"books/"+uid+"/episodes",
                               params={"per_page":50,"page":page}) as response:
                if response.status_code in (401,403):
                    raise AdapterError("yandex_auth_required" if response.status_code==401 else "yandex_forbidden")
                if response.status_code==429:
                    raise AdapterError("yandex_rate_limit")
                if 300<=response.status_code<400:
                    raise AdapterError("yandex_http_redirect")
                if response.status_code!=200:
                    raise AdapterError("serial_episodes_unavailable")
                raw=bytearray()
                for chunk in response.iter_bytes(65536):
                    raw.extend(chunk)
                    if len(raw)>MAX_METADATA*4:
                        raise AdapterError("yandex_invalid_metadata")
            data=json.loads(raw)
            rows=data.get("episodes") if isinstance(data,dict) else None
            if not isinstance(rows,list) or not rows or len(rows)>50:
                raise AdapterError("serial_incomplete")
            for row in rows:
                if not isinstance(row,dict):
                    raise AdapterError("serial_incomplete")
                ident=row.get("uuid")
                pos=row.get("position")
                if (row.get("source_type")!="serial_episode" or row.get("parent_uuid")!=uid
                        or not isinstance(ident,str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,160}",ident)
                        or ident in seen or type(pos) is not int or not 1<=pos<=total or pos in positions):
                    raise AdapterError("serial_incomplete")
                seen.add(ident)
                positions.add(pos)
                items.append({"uuid":ident,"title":clean(row.get("title")) or "Эпизод "+str(pos),"position":pos,
                              "can_be_read":row.get("can_be_read") if isinstance(row.get("can_be_read"),bool) else None})
            if len(items)==total:
                return sorted(items,key=lambda item:item["position"])
            if len(items)>total or len(rows)<50:
                raise AdapterError("serial_incomplete")
    raise AdapterError("serial_incomplete")


def inspect_book(url, transport=None):
    """Read only bounded book metadata from the existing client's service host."""
    import httpx
    url,requested_serial,canonicalized=inspection_reference(url)
    uid=reference(url)
    fmt=source_format(url)
    kind="audiobook" if fmt=="audio" else "comicbook" if fmt=="cbz" else "book"
    if not enabled():
        raise AdapterError("yandex_not_configured")
    token=read_token()
    try:
        with httpx.Client(timeout=httpx.Timeout(15,connect=5),follow_redirects=False,
                          trust_env=False,transport=transport,
                          headers={"auth-token":token,"User-Agent":"YaBooks-Server/2","Accept":"application/json"}) as client:
            with client.stream("GET","https://api.bookmate.yandex.net/api/v5/"+("audiobooks/" if fmt=="audio" else "comicbooks/" if fmt=="cbz" else "books/")+uid) as response:
                if response.status_code==401:
                    raise AdapterError("yandex_auth_required")
                if response.status_code==403:
                    raise AdapterError("yandex_forbidden")
                if response.status_code==404:
                    raise AdapterError("yandex_book_not_found")
                if response.status_code==429:
                    raise AdapterError("yandex_rate_limit")
                if 300<=response.status_code<400:
                    raise AdapterError("yandex_http_redirect")
                response.raise_for_status()
                data=bytearray()
                for chunk in response.iter_bytes(65536):
                    data.extend(chunk)
                    if len(data)>MAX_METADATA:
                        raise AdapterError("yandex_invalid_metadata")
        root=json.loads(data)
        book=root.get(kind,root) if isinstance(root,dict) else None
        if not isinstance(book,dict) or not isinstance(book.get("title"),str):
            raise AdapterError("yandex_invalid_metadata")
        def safe(value,limit=300):
            return "".join(c for c in value if c.isprintable())[:limit] if isinstance(value,str) else ""
        names=[]
        for source in (root,book):
            for key in ("authors_objects","authors"):
                items=source.get(key,[])
                if isinstance(items,str):
                    items=[items]
                if not isinstance(items,list):
                    continue
                for item in items[:30]:
                    name=safe(item.get("name") or item.get("title")) if isinstance(item,dict) else safe(item)
                    if name and name not in names:
                        names.append(name)
        result={"title":safe(book["title"]),"format":fmt,"authors":", ".join(names)[:500],
                "description":safe(book.get("annotation"),2000),
                "can_be_read":book.get("can_be_read") if isinstance(book.get("can_be_read"),bool) else None}
        if requested_serial and book.get("source_type")!="serial":
            raise AdapterError("yandex_invalid_reference")
        if fmt=="epub" and book.get("source_type")=="serial":
            total=book.get("episodes_count")
            result.update({"kind":"serial","format":"serial","source_url":"https://books.yandex.ru/serials/"+uid,
                           "episodes_count":total,"state":safe(book.get("state"),80),
                           "episodes":[],"export_supported":True})
            # Never enumerate restricted resources. Unknown or denied access is
            # shown as metadata only rather than attempting an episode request.
            if book.get("can_be_read") is True:
                result["episodes"]=inspect_serial_episodes(uid,total,token,transport)
        elif canonicalized:
            result["source_url"]=url
        if fmt=="audio":
            result["audio_export_status"]=audio_export_status(book)
            result["can_be_listened"]=book.get("can_be_listened") if isinstance(book.get("can_be_listened"),bool) else None
        return result
    except (httpx.HTTPError,OSError):
        raise AdapterError("yandex_network_error") from None
    except (ValueError,TypeError):
        raise AdapterError("yandex_invalid_metadata") from None



def inspect_collection(url,transport=None):
    """Bounded catalogue discovery using the original client's collection endpoints."""
    import httpx
    try:
        u=urlsplit(url)
        m=re.fullmatch(r"/(authors|series)/([A-Za-z0-9_-]{1,160})/?",u.path)
        if not m or u.scheme!="https" or u.hostname!="books.yandex.ru" or u.port not in (None,443) or u.username or u.password or u.query or u.fragment:
            raise ValueError()
    except ValueError:
        raise AdapterError("yandex_invalid_reference") from None
    if not enabled():
        raise AdapterError("yandex_not_configured")
    kind,raw_uid=m.groups()
    uid=slug_id(raw_uid)
    base="https://api.bookmate.yandex.net/api/v5/"
    items=[]
    seen=set()
    limited=False
    def clean(value):
        return "".join(ch for ch in value if ch.isprintable())[:300] if isinstance(value,str) else ""
    def append(row,default,index):
        if not isinstance(row,dict):
            return
        resource=row.get("resource") or row.get("book") or row.get("audiobook") or row.get("comicbook") or row
        if not isinstance(resource,dict):
            return
        typ=row.get("resource_type") or next((k for k in ("book","audiobook","comicbook") if isinstance(row.get(k),dict)),default)
        plural={"book":"books","audiobook":"audiobooks","comicbook":"comicbooks"}.get(typ)
        ident=resource.get("uuid")
        if not plural or not isinstance(ident,str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,160}",ident) or (typ,ident) in seen:
            return
        seen.add((typ,ident))
        serial=typ=="book" and resource.get("source_type")=="serial"
        items.append({"source_url":"https://books.yandex.ru/"+("serials" if serial else plural)+"/"+ident,"title":clean(resource.get("title")) or ident,
                      "format":"serial" if serial else {"book":"epub","audiobook":"audio","comicbook":"cbz"}[typ],
                      "position":clean(str(row.get("position_label") or row.get("position") or (index if kind=="series" else "")))})
    token=read_token()
    try:
        with httpx.Client(timeout=httpx.Timeout(15,connect=5),follow_redirects=False,trust_env=False,transport=transport,
                          headers={"auth-token":token,"User-Agent":"YaBooks-Server/2","Accept":"application/json"}) as client:
            targets=[("series/"+uid+"/parts","parts","book")] if kind=="series" else [("authors/"+uid+"/"+key,key,typ) for key,typ in (("books","book"),("audiobooks","audiobook"),("comicbooks","comicbook"))]
            for endpoint,key,default in targets:
                first=base+endpoint+"?per_page=50"+("&role=author" if kind=="authors" else "")
                next_url=first
                visited=set()
                for page in range(1,6):
                    if next_url in visited or len(items)>=200:
                        limited=True
                        break
                    visited.add(next_url)
                    with client.stream("GET",next_url) as response:
                        if response.status_code in (401,403):
                            raise AdapterError("yandex_auth_required" if response.status_code==401 else "yandex_forbidden")
                        if response.status_code==404:
                            raise AdapterError("yandex_collection_not_found")
                        if response.status_code==429:
                            raise AdapterError("yandex_rate_limit")
                        if 300<=response.status_code<400:
                            raise AdapterError("yandex_http_redirect")
                        response.raise_for_status()
                        raw=bytearray()
                        for chunk in response.iter_bytes(65536):
                            raw.extend(chunk)
                            if len(raw)>MAX_METADATA*4:
                                raise AdapterError("yandex_invalid_metadata")
                    data=json.loads(raw)
                    rows=data.get(key) if isinstance(data,dict) else None
                    if not isinstance(rows,list):
                        raise AdapterError("yandex_invalid_metadata")
                    before=len(items)
                    for index,row in enumerate(rows,start=before+1):
                        if len(items)>=200:
                            limited=True
                            break
                        append(row,default,index)
                    if not rows or before==len(items):
                        break
                    nxt=data.get("next_page") or data.get("next")
                    if isinstance(nxt,str) and nxt:
                        candidate=urljoin(next_url,nxt) if nxt.startswith("?") else urljoin(base,nxt)
                        parsed=urlsplit(candidate)
                        if parsed.scheme!="https" or parsed.hostname!="api.bookmate.yandex.net" or parsed.port not in (None,443) or parsed.username or parsed.password or parsed.fragment or parsed.path!="/api/v5/"+endpoint:
                            raise AdapterError("yandex_invalid_metadata")
                        next_url=candidate
                    elif len(rows)>=50:
                        next_url=first+"&page="+str(page+1)
                    else:
                        break
                else:
                    limited=True
    except (httpx.HTTPError,OSError):
        raise AdapterError("yandex_network_error") from None
    except (ValueError,TypeError):
        raise AdapterError("yandex_invalid_metadata") from None
    return {"items":items,"limited":limited,"kind":kind}


def fetch(url, target, check, mode=None, quality="max", bitrate=0, vbr="off",limits=None):
    limits=limits or audio_limits.current()
    if not enabled() or not configured():
        raise AdapterError("yandex_not_configured")
    kind=source_format(url)
    mode=mode or kind
    if not accepts_format(url,mode):
        raise AdapterError("yandex_invalid_reference")
    is_audio=kind=="audio"
    is_serial=urlsplit(url).path.startswith("/serials/")
    persistent=None
    if is_audio or is_serial:
        try:
            persistent,attempt=resume_cache.prepare(target)
        except (ValueError,OSError):
            try:
                resume_cache.cache_path(target)
            except ValueError:
                pass
            else:
                raise AdapterError("audio_cache_unavailable" if is_audio else "serial_cache_unavailable") from None
    context=nullcontext(str(attempt)) if persistent is not None else tempfile.TemporaryDirectory(prefix=".yandex-",dir=target.parent)
    with context as temp:
        out=Path(temp)/("result."+("zip" if mode in ("m4a","mp3") else mode))
        env=audio_limits.child_env(limits)
        env[progress.RESULT_ENV]="1"
        env.pop(resume_cache.ENV,None)
        env.pop(resume_cache.RENDER_ENV,None)
        if persistent is not None:
            env[resume_cache.ENV]=str(persistent/"chapters")
            if is_audio:
                env[resume_cache.RENDER_ENV]=str(resume_cache.private_dir(persistent/"rendered",True))
        proc=subprocess.Popen([sys.executable,"-m","server.yandex",url,str(out),mode,quality,str(bitrate),vbr],start_new_session=True,
                              stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL,env=env)
        deadline=time.monotonic()+(limits.timeout_minutes*60 if is_audio else 1800 if urlsplit(url).path.startswith("/serials/") else 180)
        try:
            while proc.poll() is None:
                check()
                event=progress.read_event(Path(temp)/"progress.json")
                if event:
                    progress.update(target,event)
                if time.monotonic()>=deadline:
                    raise AdapterError("yandex_timeout")
                time.sleep(.25)
            if proc.returncode:
                raise AdapterError(EXIT_ERRORS.get(proc.returncode,"yandex_transfer_failed"))
            check()
            if not out.is_file() or out.is_symlink() or not 0 < out.stat().st_size <= (limits.output_bytes if is_audio else MAX_BYTES):
                raise AdapterError("yandex_invalid_file")
            size=out.stat().st_size
            if is_audio:
                progress.capture_audio_result(target,out)
            os.replace(out,target)
            return size
        finally:
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid,signal.SIGTERM)
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid,signal.SIGKILL)
                    proc.wait()
                except ProcessLookupError:
                    proc.wait()
            if persistent is not None:
                import shutil
                shutil.rmtree(attempt,ignore_errors=True)


# Server-side transport. No imports from the CLI checkout or interactive login.
API_ORIGIN = "https://api.bookmate.yandex.net"
API_ROOT = API_ORIGIN + "/api/v5/"
RESOURCE_PATHS = {"book": "books", "audiobook": "audiobooks", "comicbook": "comicbooks"}


def normalize_resource(root, kind):
    """Translate a resource response into the existing server metadata contract."""
    from server.metadata import clean
    if not isinstance(root, dict):
        raise AdapterError("yandex_invalid_metadata")
    book = root.get(kind, root)
    if not isinstance(book, dict) or not clean(book.get("title")):
        raise AdapterError("yandex_invalid_metadata")

    def labels(value, *, split=False):
        if isinstance(value, str):
            value = value.split(",") if split else [value]
        if not isinstance(value, list):
            return []
        return [label for item in value[:100]
                if (label := clean((item.get("name") or item.get("title")) if isinstance(item, dict) else item))]

    def people(role):
        for obj in (root, book):
            names = list(dict.fromkeys(labels(obj.get(role+"_objects")) + labels(obj.get(role), split=True)))
            if names:
                return names[:30]
        return []

    series = []
    raw = book.get("series_list") or root.get("series_list")
    if isinstance(raw, list):
        for entry in raw[:30]:
            if isinstance(entry, dict) and clean(entry.get("title")):
                index = entry.get("position_label") or entry.get("position")
                if not isinstance(index, (str, int, float)) or isinstance(index, bool):
                    index = ""
                series.append({"title": clean(entry["title"]), "position_label": clean(str(index), 40)})
    cover = root.get("cover") or book.get("cover")
    cover_url = next((cover[k] for k in ("large", "medium", "small")
                      if isinstance(cover.get(k), str) and cover[k]), None) if isinstance(cover, dict) else None
    return {
        "title": clean(book.get("title")),
        "annotation": clean(book.get("annotation"), 8000),
        "language": clean(book.get("language"), 40),
        "publication_date": clean(book.get("publication_date"), 40),
        "original_year": book.get("original_year"),
        "authors": people("authors"),
        "narrators": people("narrators"),
        "genres": [name for name in labels(book.get("topics")) if name not in ("Виртуальный рассказчик", "Аудио")],
        "publishers": labels(book.get("publishers")),
        "series_list": series,
        "cover_url": cover_url,
    }


class ResourceClient:
    """Bounded authenticated JSON requests to the fixed service origin."""
    def __init__(self, token, transport=None):
        import httpx
        self.client = httpx.AsyncClient(
            timeout=httpx.Timeout(120, connect=15), follow_redirects=False,
            trust_env=False, transport=transport,
            headers={"auth-token": token, "User-Agent": "YaBooks-Server/2"})

    async def api_get(self, url):
        if not url.startswith(API_ROOT):
            raise AdapterError("yandex_forbidden")
        # A playlist may contain thousands of authorized chapter references.
        limit = 16 * MAX_METADATA if url.endswith("/playlists.json") else MAX_METADATA
        async with self.client.stream("GET", url, headers={"Accept": "application/json"}) as response:
            response.raise_for_status()
            raw = bytearray()
            async for chunk in response.aiter_bytes(65536):
                raw.extend(chunk)
                if len(raw) > limit:
                    raise AdapterError("yandex_invalid_metadata")
        try:
            result = json.loads(raw)
        except (ValueError, UnicodeError):
            raise AdapterError("yandex_invalid_metadata") from None
        if not isinstance(result, dict):
            raise AdapterError("yandex_invalid_metadata")
        return result

    async def resource(self, uid, kind):
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,160}", uid) or kind not in RESOURCE_PATHS:
            raise AdapterError("yandex_invalid_reference")
        root = await self.api_get(API_ROOT + RESOURCE_PATHS[kind] + "/" + uid)
        return root, normalize_resource(root, kind)

    async def close(self):
        await self.client.aclose()


async def export_epub(url, target, mode=None, report=progress.noop, quality="max", bitrate=0, vbr="off", *, transport=None):
    import httpx
    from server import engine, prepare_epub, prepare_cbz, prepare_audio

    try:
        token=read_token()
    except AdapterError:
        return 2
    uid=reference(url)
    fmt=source_format(url)
    kind="audiobook" if fmt=="audio" else "comicbook" if fmt=="cbz" else "book"
    client=ResourceClient(token, transport=transport)
    try:
        report("metadata")
        info,details=await client.resource(uid,kind)
        report("metadata",title=details.get("title",""))
        book=info.get(kind,info)
        if fmt=="audio":
            status=audio_export_status(book)
            if status not in ("ready","audio_playlist_required"):
                return VALIDATION_EXIT[status]
            return await export_audio(client,info,details,url,target,mode,prepare_audio,report,quality,bitrate,vbr)
        if not isinstance(book,dict) or book.get("can_be_read") is not True:
            return 3
        if urlsplit(url).path.startswith("/serials/") and book.get("source_type")!="serial":
            return VALIDATION_EXIT["serial_incomplete"]
        if fmt=="epub" and book.get("source_type")=="serial":
            return await export_serial(client,book,details,uid,target,report,token,transport=transport)
        if fmt=="cbz":
            # Only a service-provided archive, never reconstructed viewer pages.
            # A separate permission to export is required by the job API.
            meta=await client.api_get(API_ROOT+"comicbooks/"+uid+"/metadata.json")
            uris=meta.get("uris",{}) if isinstance(meta,dict) else {}
            archive=uris.get("zip") if isinstance(uris,dict) else None
            if not isinstance(archive,str) or not archive:
                return 23
            parsed=urlsplit(archive)
            # Fail closed for unknown CDN origins. Never send credentials there.
            if (parsed.scheme!="https" or parsed.hostname!="api.bookmate.yandex.net"
                    or parsed.port not in (None,443) or parsed.username or parsed.password or parsed.fragment):
                return 24
        else:
            archive=API_ROOT+"books/"+uid+"/content/v4"
        report("downloading",bytes_done=0,file_bytes=0)
        started=time.monotonic()
        async with client.client.stream("GET",archive,follow_redirects=False) as response:
            if 300<=response.status_code<400:
                return 6
            response.raise_for_status()
            total=0
            length=response.headers.get("content-length","")
            expected=int(length) if length.isdigit() and len(length)<12 else 0
            report("downloading",bytes_done=0,file_bytes=0,file_total=expected)
            with target.open("xb") as f:
                async for chunk in response.aiter_bytes(65536):
                    total+=len(chunk)
                    if total>MAX_BYTES:
                        return 13
                    f.write(chunk)
                    report("downloading",force=False,bytes_done=total,file_bytes=total,file_total=expected,rate=int(total/max(.001,time.monotonic()-started)))
                f.flush()
                os.fsync(f.fileno())
        if not total:
            return 12
        report("processing",bytes_done=total)
        if fmt=="epub":
            engine.normalize_epub(target,lambda:None)
            prepare_epub.prepare(target,details,url)
        else:
            prepare_cbz.prepare(target,details,url)
        return 0
    except httpx.HTTPStatusError as exc:
        if 300<=exc.response.status_code<400:
            return 6
        if exc.response.status_code==429:
            return 15
        return {401:33,403:34,404:35}.get(exc.response.status_code,4)
    except AdapterError as exc:
        return VALIDATION_EXIT.get(str(exc),4)
    except (engine.ProviderError,prepare_epub.PreparationError,prepare_audio.AudioError) as exc:
        return VALIDATION_EXIT.get(str(exc),5)
    except Exception:
        return 4
    finally:
        await client.close()


def serial_etag(value):
    # Weak validators are valid for conditional GET, never for byte-range resume.
    return value if isinstance(value,str) and len(value)<=256 and re.fullmatch(r'(?:W/)?"[!#-~]*"',value) else None


async def export_serial(client,book,details,uid,target,report,token,*,transport=None):
    """Only for an explicitly authorized export job. Recheck all episodes."""
    import zipfile
    from server import engine, prepare_serial
    report("chapters")
    episodes=await asyncio.to_thread(inspect_serial_episodes,uid,book.get("episodes_count"),token,transport)
    if not episodes:
        return VALIDATION_EXIT["serial_incomplete"]
    if any(item.get("can_be_read") is not True for item in episodes):
        return VALIDATION_EXIT["serial_episode_denied"]
    total=0
    reused=0
    started=time.monotonic()
    cache_dir=os.environ.get(resume_cache.ENV)
    try:
        cache=resume_cache.Cache(cache_dir) if cache_dir else None
        if cache:
            cache.record_total(len(episodes))
    except (OSError,ValueError):
        return VALIDATION_EXIT["serial_cache_unavailable"]
    with tempfile.TemporaryDirectory(prefix=".serial-episodes-",dir=target.parent) as tmp:
        files=[]
        for index,item in enumerate(episodes):
            if index:
                await asyncio.sleep(1)
            n=index+1
            url=API_ROOT+"books/"+item["uuid"]+"/content/v4"
            key=resume_cache.legacy_identity("serial:"+uid,"epub-v1",token,n,item["title"],url)
            hit=None
            etag=None
            if cache:
                hit=cache.get(n,".epub",key)
                if hit:
                    try:
                        etag=serial_etag(resume_cache.read_record(cache.paths(n,".epub")[1]).get("etag"))
                    except (OSError,ValueError,TypeError):
                        etag=None
            headers={"If-None-Match":etag} if hit and etag else {}
            report("downloading",chapters_done=index,chapters_total=len(episodes),chapter=n,bytes_done=total,reused_chapters=reused)
            async with client.client.stream("GET",url,headers=headers,follow_redirects=False) as response:
                if response.status_code==304 and hit and etag:
                    part,done=hit
                    if total+done>MAX_BYTES:
                        return 13
                    engine.validate(part,"epub",lambda:None,repair_mimetype=True)
                    total+=done
                    reused+=1
                    files.append((item["title"],part))
                    report("downloading",chapters_done=n,chapters_total=len(episodes),bytes_done=total,reused_chapters=reused)
                    continue
                if 300<=response.status_code<400:
                    return 6
                response.raise_for_status()
                if response.status_code!=200 or response.headers.get("content-type","").split(";",1)[0].strip().lower()!="application/epub+zip":
                    return VALIDATION_EXIT["serial_episode_invalid"]
                length=response.headers.get("content-length","")
                expected=int(length) if length.isdigit() and len(length)<12 and not response.headers.get("content-encoding") else 0
                done=0
                validator=serial_etag(response.headers.get("etag"))
                try:
                    part=cache.begin(n,".epub") if cache else Path(tmp)/f"{n:03d}.epub"
                except (OSError,ValueError):
                    return VALIDATION_EXIT["serial_cache_unavailable"]
                with part.open("xb") as out:
                    async for chunk in response.aiter_bytes(65536):
                        done+=len(chunk)
                        if total+done>MAX_BYTES:
                            return 13
                        out.write(chunk)
                        report("downloading",force=False,chapters_done=index,chapters_total=len(episodes),chapter=index+1,
                               bytes_done=total+done,file_bytes=done,file_total=expected,reused_chapters=reused,rate=int((total+done)/max(.001,time.monotonic()-started)))
                if not done or (expected and done!=expected):
                    return VALIDATION_EXIT["serial_episode_invalid"]
            engine.validate(part,"epub",lambda:None,repair_mimetype=True)
            with zipfile.ZipFile(part) as archive:
                if any(name.lower() in prepare_serial.PROTECTED for name in archive.namelist()):
                    return VALIDATION_EXIT["encrypted_epub_unsupported"]
            if cache:
                try:
                    part=cache.commit(n,".epub",key,part,done,etag=validator)
                except (OSError,ValueError):
                    return VALIDATION_EXIT["serial_cache_unavailable"]
            total+=done
            files.append((item["title"],part))
            report("downloading",chapters_done=n,chapters_total=len(episodes),bytes_done=total,reused_chapters=reused)
        cover=None
        cover_url=details.get("cover_url")
        if isinstance(cover_url,str):
            report("cover",chapters_done=len(episodes),chapters_total=len(episodes),bytes_done=total)
            try:
                from server.covers import MAX_IMAGE
                cover_path=Path(tmp)/"series-cover"
                # Public HTTPS image, bounded, DNS-pinned, never send account token.
                await asyncio.to_thread(fetch_audio_file,cover_url,cover_path,None,MAX_IMAGE)
                cover=prepare_serial.cover_jpeg(cover_path)
            except (AdapterError,engine.ProviderError,OSError,ValueError):
                pass
        report("packaging",chapters_done=len(episodes),chapters_total=len(episodes),bytes_done=total,reused_chapters=reused)
        prepare_serial.merge(files,target,details,"https://books.yandex.ru/serials/"+uid,cover=cover)
    return 0


API_HOST = "api.bookmate.yandex.net"


def media_reference(link):
    if not isinstance(link,str) or not 0<len(link)<=8192 or not link.isascii() or any(ord(ch)<=32 or ord(ch)==127 for ch in link) or "\\" in link:
        raise AdapterError("audio_file_origin_unsupported")
    try:
        p=urlsplit(link)
        if p.scheme!="https" or not p.hostname or p.port not in (None,443) or p.username or p.password or p.fragment:
            raise ValueError()
    except ValueError:
        raise AdapterError("audio_file_origin_unsupported") from None
    # CDN domains may change. PinnedHTTPS validates public IP addresses
    # before connecting, including every redirect. Never forward the token.
    return p


def direct_audio_link(link, *, offline=False):
    """Resolve the file-form of a service-supplied offline chapter reference."""
    if not isinstance(link,str) or not link:
        return None
    p=media_reference(link)
    if offline and p.path.lower().endswith(".m3u8"):
        # Compatibility with the original CLI; preserve signed query parameters.
        p=p._replace(path=p.path[:-5]+".m4a")
        return urlunsplit(p)
    if p.path.lower().endswith((".m4a",".mp3")):
        return link
    return None


def playlist_files(playlist,limit,quality="max",variants=None):
    """Select chapters in the same quality priority as the original CLI."""
    tracks=playlist.get("tracks") if isinstance(playlist,dict) else None
    if not isinstance(tracks,list) or not 0<len(tracks)<=limit:
        raise AdapterError("audio_incomplete")
    if playlist.get("encrypted") or playlist.get("drm"):
        raise AdapterError("audio_access_denied")
    selected=[]
    for track in tracks:
        if not isinstance(track,dict) or type(track.get("number")) is not int:
            raise AdapterError("audio_incomplete")
        if track.get("encrypted") or track.get("drm") or track.get("can_be_read") is False or track.get("can_be_listened") is False:
            raise AdapterError("audio_access_denied")
        offered=track.get("download")
        if isinstance(offered,dict) and offered.get("allowed") is False:
            raise AdapterError("audio_access_denied")
        link=None
        variant="direct"
        if isinstance(offered,dict) and offered.get("allowed") is True:
            if offered.get("encrypted") or offered.get("drm"):
                raise AdapterError("audio_access_denied")
            link=direct_audio_link(offered.get("url"))
        if not link:
            offline=track.get("offline")
            if not isinstance(offline,dict):
                raise AdapterError("audio_offline_unavailable")
            if offline.get("allowed") is False or offline.get("encrypted") or offline.get("drm"):
                raise AdapterError("audio_access_denied")
            for tier in (("min_bit_rate","max_bit_rate") if quality=="min" else ("max_bit_rate","min_bit_rate")):
                entry=offline.get(tier)
                if not isinstance(entry,dict) or not entry.get("url"):
                    continue
                if entry.get("allowed") is False or entry.get("encrypted") or entry.get("drm"):
                    raise AdapterError("audio_access_denied")
                link=direct_audio_link(entry["url"],offline=True)
                if link:
                    variant=tier
                    break
        if not link:
            raise AdapterError("audio_offline_unavailable")
        if variants is not None:
            variants[track["number"]]=variant
        selected.append((track["number"],track.get("title",""),link))
    return ordered_files(selected)


def fetch_audio_file(link,path,token,limit,on_bytes=None,*,resume_key=None,on_resume=None):
    """Bounded authorized HTTPS transfer with verified partial checkpoints."""
    from server import engine
    import http.client
    import hashlib
    path=Path(path)
    saved,hasher=resume_cache.recover_partial(path,resume_key,limit) if resume_key else (None,None)
    seen=set()
    redirected=0
    fallback=False
    while redirected<=5:
        p=media_reference(link)
        if link in seen:
            raise AdapterError("yandex_http_redirect")
        seen.add(link)
        # Bind validators to the actual resource (including the origin), not
        # merely the requested chapter. No raw CDN URL is stored.
        resource=resume_cache.identity("transfer","",None,1,"",link,"direct")
        offset=saved["size"] if saved and saved["resource"]==resource else 0
        conn=engine.PinnedHTTPS(p.hostname,timeout=20)
        try:
            headers={"User-Agent":"YaBooks-Server/2","Accept-Encoding":"identity"}
            if p.hostname==API_HOST and token:
                headers["auth-token"]=token
            if offset:
                headers.update({"Range":f"bytes={offset}-","If-Range":saved["etag"]})
            conn.request("GET",(p.path or "/")+("?" + p.query if p.query else ""),headers=headers)
            with conn.getresponse() as response:
                if response.status in engine.REDIRECT_CODES:
                    location=response.getheader("Location")
                    if not location:
                        raise AdapterError("yandex_http_redirect")
                    link=urljoin(link,location)
                    redirected+=1
                    continue
                if response.status not in (200,206) and not (offset and response.status==416):
                    raise AdapterError({401:"yandex_auth_required",403:"yandex_forbidden",404:"yandex_book_not_found",429:"yandex_rate_limit"}.get(response.status,"yandex_network_error"))
                if response.getheader("Content-Encoding","identity").lower()!="identity":
                    raise AdapterError("audio_invalid_input")
                length=response.getheader("Content-Length")
                expected=int(length) if length is not None else None
                etag=response.getheader("ETag")
                if response.status==206 or response.status==416:
                    match=re.fullmatch(r"bytes ([0-9]+)-([0-9]+)/([0-9]+)",response.getheader("Content-Range",""))
                    valid=(response.status==206 and offset and match
                           and tuple(map(int,match.groups()))==(offset,saved["total"]-1,saved["total"])
                           and expected==saved["total"]-offset and etag==saved["etag"])
                    if not valid:
                        if not offset or fallback:
                            raise AdapterError("audio_file_incomplete")
                        resume_cache.discard_partial(path)
                        saved=hasher=None
                        fallback=True
                        seen.remove(link)
                        continue
                    total=saved["total"]
                else:
                    # A full 200 means Range was ignored or the validator changed.
                    if resume_key:
                        resume_cache.discard_partial(path)
                    offset=0
                    hasher=hashlib.sha256()
                    total=expected
                if total is not None and not 0<total<=limit:
                    raise AdapterError("audio_size_limit")
                settings=audio_limits.current()
                if not audio_limits.has_space(path.parent,settings,(total-offset) if total else 0):
                    raise AdapterError("audio_disk_space")
                size=offset
                next_space_check=offset
                checkpoint_at=offset
                resumable=bool(resume_key and total and resume_cache.strong_etag(etag))
                if on_resume:
                    on_resume(offset)
                if on_bytes:
                    on_bytes(size,total or 0)
                flags=os.O_WRONLY|os.O_NOFOLLOW|os.O_NONBLOCK
                flags|=os.O_APPEND if offset else os.O_CREAT|os.O_EXCL
                fd=os.open(path,flags,0o600)
                with os.fdopen(fd,"ab" if offset else "wb") as out:
                    if not stat.S_ISREG(os.fstat(out.fileno()).st_mode) or os.fstat(out.fileno()).st_size!=offset:
                        raise AdapterError("audio_invalid_input")
                    def save():
                        nonlocal checkpoint_at
                        if resumable and checkpoint_at<size<total:
                            out.flush()
                            os.fsync(out.fileno())
                            resume_cache.checkpoint(path,resume_key,resource,etag,total,size,hasher.hexdigest())
                            checkpoint_at=size
                    try:
                        while chunk:=response.read1(65536):
                            if size+len(chunk)>limit or total is not None and size+len(chunk)>total:
                                raise AdapterError("audio_size_limit")
                            if size>=next_space_check:
                                if not audio_limits.has_space(path.parent,settings,len(chunk)):
                                    raise AdapterError("audio_disk_space")
                                next_space_check=size+8*1024**2
                            out.write(chunk)
                            if resumable:
                                hasher.update(chunk)
                            size+=len(chunk)
                            if resumable and size-checkpoint_at>=4*1024**2:
                                save()
                            if on_bytes:
                                on_bytes(size,total or 0)
                    finally:
                        save()
                if not size or (total is not None and size!=total):
                    raise AdapterError("audio_file_incomplete")
                return size
        except engine.ProviderError as exc:
            code=str(exc)
            raise AdapterError(code if code in ("non_public_address","dns_failed","tls_failed") else "yandex_network_error") from None
        except (OSError,http.client.HTTPException,ValueError):
            raise AdapterError("yandex_network_error") from None
        finally:
            conn.close()
    raise AdapterError("yandex_http_redirect")


def ordered_files(selected):
    selected.sort(key=lambda item:item[0])
    if [n for n,_,_ in selected]!=list(range(1,len(selected)+1)):
        raise AdapterError("audio_incomplete")
    return selected


async def export_audio(client,info,details,url,target,mode,audio,report=progress.noop,quality="max",bitrate=0,vbr="off"):
    """Use the authorized chapter listing and the original offline file convention."""
    if mode not in audio.FORMATS:
        return 25
    book=info.get("audiobook",info)
    status=audio_export_status(book)
    if status not in ("ready","audio_playlist_required"):
        return VALIDATION_EXIT[status]
    limits=audio_limits.current()
    report("chapters")
    variants={}
    try:
        if status=="ready":
            tracks=book["export"]["chapters"]
            if not 0<len(tracks)<=limits.chapters:
                return 26
            validated=[]
            for track in tracks:
                if not isinstance(track,dict) or type(track.get("number")) is not int:
                    return 26
                if track.get("encrypted") or track.get("drm"):
                    return 31
                link=direct_audio_link(track.get("url"))
                if not link:
                    return 36
                variants[track["number"]]="export"
                validated.append((track["number"],track.get("title",""),link))
            validated=ordered_files(validated)
        else:
            uid=reference(url)
            playlist=await client.api_get("https://api.bookmate.yandex.net/api/v5/audiobooks/"+uid+"/playlists.json")
            validated=playlist_files(playlist,limits.chapters,quality,variants)
    except AdapterError as exc:
        return VALIDATION_EXIT.get(str(exc),25)
    cache_dir=os.environ.get(resume_cache.ENV)
    try:
        cache=resume_cache.Cache(cache_dir) if cache_dir else None
    except OSError:
        return VALIDATION_EXIT["audio_cache_unavailable"]
    with tempfile.TemporaryDirectory(prefix=".audio-source-",dir=target.parent) as tmp:
        root=Path(tmp)
        chapters=[]
        total=0
        count=len(validated)
        if cache:
            try:
                cache.record_total(count)
            except (OSError,ValueError):
                return VALIDATION_EXIT["audio_cache_unavailable"]
        cached={}
        token=client.client.headers.get("auth-token")
        if cache:
            for n,title,link in validated:
                ext=Path(urlsplit(link).path).suffix.lower()
                key=resume_cache.identity(url,quality,token,n,title,link,variants.get(n))
                hit=cache.get(n,ext,key,resume_cache.legacy_identity(url,quality,token,n,title,link),
                              resume_cache.previous_identity(url,quality,token,n,title,link))
                if hit:
                    path,size=hit
                    if size>limits.chapter_bytes:
                        return VALIDATION_EXIT["audio_chapter_limit"]
                    total+=size
                    if total>limits.source_bytes:
                        return VALIDATION_EXIT["audio_source_limit"]
                    cached[n]=(path,size)
        reused=len(cached)
        network_total=count-reused
        network_done=0
        network_bytes=0
        started=time.monotonic()
        report("downloading",chapters_done=reused,chapters_total=count,bytes_done=total,reused_chapters=reused,network_done=0,network_total=network_total)
        for n,title,link in validated:
            ext=Path(urlsplit(link).path).suffix.lower()
            if n in cached:
                chapters.append((n,title,cached[n][0]))
                continue
            key=resume_cache.identity(url,quality,token,n,title,link,variants.get(n))
            try:
                path=cache.download_path(n,ext) if cache else root/(str(n)+ext)
            except (OSError,ValueError):
                return VALIDATION_EXIT["audio_cache_unavailable"]
            resumed=0
            def on_resume(offset):
                nonlocal resumed
                resumed=offset
            def event(size=0,expected=0,force=True):
                report("downloading",force=force,chapters_done=reused+network_done,chapters_total=count,chapter=n,
                       bytes_done=total+size,file_bytes=size,file_total=expected,
                       rate=int((network_bytes+max(0,size-resumed))/max(.001,time.monotonic()-started)),resumed_bytes=resumed,
                       reused_chapters=reused,network_done=network_done,network_total=network_total)
            event()
            remaining=limits.source_bytes-total
            if remaining<=0:
                return VALIDATION_EXIT["audio_source_limit"]
            try:
                size=await asyncio.to_thread(fetch_audio_file,link,path,token,min(limits.chapter_bytes,remaining),lambda size,expected:event(size,expected,False),resume_key=key if cache else None,on_resume=on_resume)
                if cache:
                    path=cache.commit(n,ext,key,path,size)
            except AdapterError as exc:
                code=str(exc)
                if code=="audio_size_limit":
                    code="audio_source_limit" if remaining<=limits.chapter_bytes else "audio_chapter_limit"
                return VALIDATION_EXIT.get(code,4)
            except (OSError,ValueError):
                return VALIDATION_EXIT["audio_cache_unavailable"]
            total+=size
            network_bytes+=size-resumed
            network_done+=1
            chapters.append((n,title,path))
            report("downloading",chapters_done=reused+network_done,chapters_total=count,bytes_done=total,
                   rate=int(network_bytes/max(.001,time.monotonic()-started)),reused_chapters=reused,network_done=network_done,network_total=network_total)
        report("cover",chapters_done=count,chapters_total=count,bytes_done=total)
        cover=None
        cover_url=details.get("cover_url")
        if isinstance(cover_url,str):
            try:
                coverfile=root/"source-cover"
                await asyncio.to_thread(fetch_audio_file,cover_url,coverfile,client.client.headers.get("auth-token"),8*1024**2)
                cover=coverfile.read_bytes()
            except (AdapterError,OSError):
                pass
        def audio_progress(stage,**fields):
            report(stage,bytes_done=total,**fields)
        result=audio.render(chapters,details,url,mode,target,cover,report=audio_progress,bitrate=bitrate,vbr=vbr)
        progress.write_audio_result(target,result)
        return 0


if __name__=="__main__":
    if len(sys.argv) not in (3,4,6,7) or not enabled() or not configured():
        raise SystemExit(2)
    try:
        raise SystemExit(asyncio.run(export_epub(sys.argv[1],Path(sys.argv[2]),sys.argv[3] if len(sys.argv)>=4 else None,progress.Reporter(Path(sys.argv[2]).parent/"progress.json"),sys.argv[4] if len(sys.argv)>=6 else "max",int(sys.argv[5]) if len(sys.argv)>=6 else 0,sys.argv[6] if len(sys.argv)==7 else "off")))
    except Exception:
        raise SystemExit(4)
