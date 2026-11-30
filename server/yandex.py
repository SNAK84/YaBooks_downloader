"""Opt-in adapter for authorized, unencrypted EPUB exports via the local client.

No interactive authentication, no DRM removal, no retry on access denial.
"""
import asyncio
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


class AdapterError(Exception):
    pass


def reference(url):
    try:
        u = urlsplit(url)
        if u.scheme != "https" or u.hostname != "books.yandex.ru" or u.port not in (None,443) or u.username or u.password or u.query or u.fragment:
            raise ValueError()
        match = re.fullmatch(r"/books/([a-zA-Z0-9_-]{1,160})/?", u.path)
        if not match:
            raise ValueError()
        value = match.group(1)
        candidate = value.rsplit("-",1)[-1]
        return candidate if "-" in value and 6 <= len(candidate) <= 12 else value
    except ValueError:
        raise AdapterError("yandex_invalid_reference") from None


def enabled():
    return os.environ.get("YABOOKS_YANDEX_ENABLED","0")=="1"


def configured():
    try:
        st=TOKEN.lstat()
        return stat.S_ISREG(st.st_mode) and not st.st_mode & 0o077 and 0 < st.st_size <= 4096 and (SOURCE/"src/downloader.py").is_file()
    except OSError:
        return False


def fetch(url, target, check):
    if not enabled() or not configured():
        raise AdapterError("yandex_not_configured")
    reference(url)
    with tempfile.TemporaryDirectory(prefix=".yandex-", dir=target.parent) as temp:
        out=Path(temp)/"result.epub"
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
            codes={2:"yandex_not_configured",3:"yandex_access_denied",4:"yandex_network_error",5:"yandex_invalid_file",6:"yandex_http_redirect"}
            if proc.returncode:
                raise AdapterError(codes.get(proc.returncode,"yandex_transfer_failed"))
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
    from server import engine
    sys.path.insert(0,str(SOURCE))
    from src.downloader import YandexBooksDownloader
    from src.config import URLS

    class NonInteractive(YandexBooksDownloader):
        async def api_get(self,url):
            response=await self.client.get(url,follow_redirects=False)
            response.raise_for_status()
            return response.json()

    token=TOKEN.read_text(encoding="utf-8").strip()
    if not token or len(token)>4096 or any(ord(c)<33 or ord(c)>126 for c in token):
        return 2
    uid=reference(url)
    client=NonInteractive()
    try:
        await client.initialize(token)
        # Do not imitate a mobile device or automatically follow redirects.
        client.client.headers.pop("app-user-agent",None)
        client.client.headers["User-Agent"]="YaBooks-Server/2"
        client.client.follow_redirects=False
        info,_=await client.get_resource_info(uid,"book")
        book=info.get("book",info)
        if not isinstance(book,dict) or book.get("can_be_read") is not True:
            return 3
        # Preserve the original file; do not rewrite metadata or remove encryption.
        async with client.client.stream("GET",URLS["book_content"].format(uuid=uid),follow_redirects=False) as response:
            if 300<=response.status_code<400:
                return 6
            response.raise_for_status()
            total=0
            with target.open("xb") as f:
                async for chunk in response.aiter_bytes(65536):
                    total+=len(chunk)
                    if total>MAX_BYTES:
                        return 5
                    f.write(chunk)
                f.flush()
                os.fsync(f.fileno())
        if not total:
            return 5
        engine.validate(target,"epub",lambda:None)
        return 0
    except httpx.HTTPStatusError as exc:
        if 300<=exc.response.status_code<400:
            return 6
        return 3 if exc.response.status_code in (401,403,404) else 4
    except engine.ProviderError:
        return 5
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
