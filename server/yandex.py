"""Opt-in adapter for authorized, unencrypted EPUB exports via the local client.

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
import time
from pathlib import Path
from urllib.parse import urlsplit

SOURCE = Path("/legacy")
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
}
VALIDATION_EXIT = {value:code for code,value in EXIT_ERRORS.items()}
TOKEN_LOCK = threading.RLock()


class AdapterError(Exception):
    pass


def reference(url):
    try:
        u = urlsplit(url)
        if u.scheme != "https" or u.hostname != "books.yandex.ru" or u.port not in (None,443) or u.username or u.password or u.query or u.fragment:
            raise ValueError()
        match = re.fullmatch(r"/(?:books|comicbooks)/([a-zA-Z0-9_-]{1,160})/?", u.path)
        if not match:
            raise ValueError()
        value = match.group(1)
        candidate = value.rsplit("-",1)[-1]
        return candidate if "-" in value and 6 <= len(candidate) <= 12 else value
    except ValueError:
        raise AdapterError("yandex_invalid_reference") from None


def source_format(url):
    reference(url)
    return "cbz" if urlsplit(url).path.startswith("/comicbooks/") else "epub"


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
        return (SOURCE/"src/downloader.py").is_file()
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


def inspect_book(url, transport=None):
    """Read only bounded book metadata from the existing client's service host."""
    import httpx
    uid=reference(url)
    fmt=source_format(url)
    kind="comicbook" if fmt=="cbz" else "book"
    if not enabled():
        raise AdapterError("yandex_not_configured")
    token=read_token()
    try:
        with httpx.Client(timeout=httpx.Timeout(15,connect=5),follow_redirects=False,
                          trust_env=False,transport=transport,
                          headers={"auth-token":token,"User-Agent":"YaBooks-Server/2","Accept":"application/json"}) as client:
            with client.stream("GET","https://api.bookmate.yandex.net/api/v5/"+("comicbooks/" if fmt=="cbz" else "books/")+uid) as response:
                if response.status_code in (401,403):
                    raise AdapterError("yandex_access_denied")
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
        return {"title":safe(book["title"]),"format":fmt,"authors":", ".join(names)[:500],
                "description":safe(book.get("annotation"),2000),
                "can_be_read":book.get("can_be_read") if isinstance(book.get("can_be_read"),bool) else None}
    except (httpx.HTTPError,OSError):
        raise AdapterError("yandex_network_error") from None
    except (ValueError,TypeError):
        raise AdapterError("yandex_invalid_metadata") from None


def fetch(url, target, check):
    if not enabled() or not configured():
        raise AdapterError("yandex_not_configured")
    reference(url)
    with tempfile.TemporaryDirectory(prefix=".yandex-", dir=target.parent) as temp:
        out=Path(temp)/("result."+source_format(url))
        proc=subprocess.Popen([sys.executable,"-m","server.yandex",url,str(out)],
                              stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL)
        deadline=time.monotonic()+180
        try:
            while proc.poll() is None:
                check()
                if time.monotonic()>=deadline:
                    raise AdapterError("yandex_timeout")
                time.sleep(.25)
            if proc.returncode:
                raise AdapterError(EXIT_ERRORS.get(proc.returncode,"yandex_transfer_failed"))
            check()
            if not out.is_file() or out.is_symlink() or not 0 < out.stat().st_size <= MAX_BYTES:
                raise AdapterError("yandex_invalid_file")
            size=out.stat().st_size
            os.replace(out,target)
            return size
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


async def export_epub(url, target):
    # Use the existing local client without the interactive 401 handler.
    import httpx
    from server import engine, prepare_epub, prepare_cbz
    sys.path.insert(0,str(SOURCE))
    from src.downloader import YandexBooksDownloader
    from src.config import URLS

    class NonInteractive(YandexBooksDownloader):
        async def api_get(self,url):
            response=await self.client.get(url,follow_redirects=False)
            response.raise_for_status()
            return response.json()

    try:
        token=read_token()
    except AdapterError:
        return 2
    uid=reference(url)
    fmt=source_format(url)
    kind="comicbook" if fmt=="cbz" else "book"
    client=NonInteractive()
    try:
        await client.initialize(token)
        # Do not imitate a mobile device or automatically follow redirects.
        client.client.headers.pop("app-user-agent",None)
        client.client.headers["User-Agent"]="YaBooks-Server/2"
        client.client.follow_redirects=False
        info,details=await client.get_resource_info(uid,kind)
        book=info.get(kind,info)
        if not isinstance(book,dict) or book.get("can_be_read") is not True:
            return 3
        if fmt=="cbz":
            # Only a service-provided archive, never reconstructed viewer pages.
            # A separate permission to export is required by the job API.
            meta=await client.api_get(URLS["comicbook_meta"].format(uuid=uid))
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
            archive=URLS["book_content"].format(uuid=uid)
        async with client.client.stream("GET",archive,follow_redirects=False) as response:
            if 300<=response.status_code<400:
                return 6
            response.raise_for_status()
            total=0
            with target.open("xb") as f:
                async for chunk in response.aiter_bytes(65536):
                    total+=len(chunk)
                    if total>MAX_BYTES:
                        return 13
                    f.write(chunk)
                f.flush()
                os.fsync(f.fileno())
        if not total:
            return 12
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
        return 3 if exc.response.status_code in (401,403,404) else 4
    except (engine.ProviderError,prepare_epub.PreparationError) as exc:
        return VALIDATION_EXIT.get(str(exc),5)
    except Exception:
        return 4
    finally:
        await client.close()


if __name__=="__main__":
    if len(sys.argv)!=3 or not enabled() or not configured():
        raise SystemExit(2)
    try:
        raise SystemExit(asyncio.run(export_epub(sys.argv[1],Path(sys.argv[2]))))
    except Exception:
        raise SystemExit(4)
