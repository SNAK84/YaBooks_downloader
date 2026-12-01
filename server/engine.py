"""Public HTTPS provider for authorized, unencrypted EPUB/CBZ."""
import http.client
import fcntl
import stat
import ipaddress
import logging
import os
import re
import socket
import ssl
import threading
import time
import zipfile
import copy
import shutil
import tempfile
from pathlib import Path
from pathlib import PurePosixPath
from urllib.parse import urlsplit, parse_qsl, urljoin
from server import queue, metadata, yandex, prepare_audio, progress, audio_assets, audio_limits, storage, resume_cache

LOG = logging.getLogger(__name__)
MAX_BYTES = 100 * 1024 * 1024
MAX_EXPANDED = 300 * 1024 * 1024
FORMATS = ("epub", "cbz")
CONNECT_TIMEOUT = 10
RESPONSE_TIMEOUT = 60
READ_TIMEOUT = 60
MAX_REDIRECTS = 5
REDIRECT_CODES = frozenset({301, 302, 303, 307, 308})


class ProviderError(Exception):
    pass


class Interrupted(Exception):
    pass


def acquire_instance_lock(db_path):
    """One running application per data directory; do not unlink the lock inode."""
    root=Path(db_path).parent
    root.mkdir(parents=True,exist_ok=True)
    fd=os.open(root/".yabooks-instance.lock",os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise RuntimeError("Unsafe application lock file")
        try:
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Another YaBooks instance is using this data directory") from None
        return fd
    except BaseException:
        os.close(fd)
        raise


def check_reference(url):
    try:
        u = urlsplit(url)
        if (u.scheme != "https" or not u.hostname
                or u.username or u.password or u.fragment or u.port not in (None,443)
                or not u.path.isascii() or any(ord(c)<=32 or ord(c)==127 for c in url)
                or chr(92) in url):
            raise ValueError()
        # Reject non-public IP literals immediately; DNS names are checked at every connection.
        try:
            address = ipaddress.ip_address(u.hostname)
        except ValueError:
            address = None
        if address is not None and (not address.is_global or address.is_multicast):
            raise ValueError()
        if u.query:
            pairs = parse_qsl(u.query, keep_blank_values=True, strict_parsing=True, max_num_fields=2, encoding="ascii", errors="strict")
            params = dict(pairs)
            if len(params) != len(pairs) or set(params) != {"out", "md5"}:
                raise ValueError()
            if params["out"] not in FORMATS or not re.fullmatch(r"[a-fA-F0-9]{32}", params["md5"]):
                raise ValueError()
        return u
    except (ValueError, UnicodeError):
        raise ProviderError("source_not_allowed") from None


def public_addresses(host):
    try:
        addresses = socket.getaddrinfo(host,443,type=socket.SOCK_STREAM)
    except socket.gaierror:
        raise ProviderError("dns_failed") from None
    if not addresses or any(not ipaddress.ip_address(a[4][0]).is_global or ipaddress.ip_address(a[4][0]).is_multicast for a in addresses):
        raise ProviderError("non_public_address")
    return addresses


class PinnedHTTPS(http.client.HTTPSConnection):
    def connect(self):
        # Connect to the checked numeric address; TLS still verifies the hostname.
        error = "connection_failed"
        for family, kind, proto, _, address in public_addresses(self.host):
            raw = socket.socket(family, kind, proto)
            raw.settimeout(self.timeout)
            try:
                raw.connect(address)
                self.sock = ssl.create_default_context().wrap_socket(raw, server_hostname=self.host)
                return
            except ssl.SSLError:
                raw.close()
                raise ProviderError("tls_failed") from None
            except TimeoutError:
                error = "connect_timeout"
                raw.close()
            except OSError:
                raw.close()
        raise ProviderError(error)


def fetch(url, target, check, *, catalog=None):
    deadline = time.monotonic() + 180
    seen = set()
    for hop in range(MAX_REDIRECTS + 1):
        check()
        if url in seen:
            raise ProviderError("redirect_loop")
        seen.add(url)
        if catalog is not None:
            from server import opds
            headers=opds.auth_headers(catalog,url)
            result=fetch_one(url,target,check,deadline,auth=headers)
        else:
            result = fetch_one(url, target, check, deadline)
        if isinstance(result, int):
            return result
        if hop == MAX_REDIRECTS:
            raise ProviderError("redirect_limit")
        url = result
    raise ProviderError("redirect_limit")


def fetch_one(url, target, check, deadline, *, auth=None):
    u = check_reference(url)
    conn = PinnedHTTPS(u.hostname, timeout=CONNECT_TIMEOUT)
    total = 0
    stage = "connect"
    try:
        check()
        if time.monotonic() >= deadline:
            raise ProviderError("timeout")
        conn.request("GET",(u.path or "/")+("?" + u.query if u.query else ""),headers={"Accept-Encoding":"identity","User-Agent":"YaBooks-Direct/1",**(auth or {})})
        stage = "response"
        if conn.sock is not None:
            conn.sock.settimeout(RESPONSE_TIMEOUT)
        with conn.getresponse() as response:
            stage = "read"
            check()
            # The response may own the socket if the server closes the connection.
            if conn.sock is not None:
                conn.sock.settimeout(READ_TIMEOUT)
            if response.status in REDIRECT_CODES:
                location = response.getheader("Location")
                if not location or len(location) > 2048 or any(ord(c)<=32 or ord(c)==127 for c in location) or chr(92) in location:
                    raise ProviderError("redirect_invalid")
                try:
                    next_url = urljoin(url, location)
                    check_reference(next_url)
                except (ValueError, ProviderError):
                    raise ProviderError("redirect_not_allowed") from None
                return next_url
            if response.status != 200:
                raise ProviderError("http_status_"+str(response.status))
            if response.getheader("Content-Encoding","identity").lower() != "identity":
                raise ProviderError("unsupported_encoding")
            length = response.getheader("Content-Length")
            expected = int(length) if length is not None else None
            if expected is not None and not 0 < expected <= MAX_BYTES:
                raise ProviderError("size_limit")
            started=time.monotonic()
            last=0
            progress.update(target,{"stage":"downloading","bytes_done":0,"file_bytes":0,"file_total":expected or 0})
            with target.open("xb") as out:
                while True:
                    check()
                    if time.monotonic() > deadline:
                        raise ProviderError("timeout")
                    chunk = response.read1(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_BYTES:
                        raise ProviderError("size_limit")
                    out.write(chunk)
                    now=time.monotonic()
                    if now-last>=1:
                        progress.update(target,{"stage":"downloading","bytes_done":total,"file_bytes":total,"file_total":expected or 0,"rate":int(total/max(.001,now-started))})
                        last=now
                if not total or (expected is not None and expected != total):
                    raise ProviderError("incomplete_file")
                out.flush()
                os.fsync(out.fileno())
    except TimeoutError:
        raise ProviderError(stage + "_timeout") from None
    except ssl.SSLError:
        raise ProviderError("tls_failed") from None
    except socket.gaierror:
        raise ProviderError("dns_failed") from None
    except http.client.IncompleteRead:
        raise ProviderError("incomplete_file") from None
    except http.client.HTTPException:
        raise ProviderError("http_protocol_error") from None
    except (ConnectionError, OSError):
        raise ProviderError("io_failed") from None
    finally:
        conn.close()
    return total


def validate(path, fmt, check, *, repair_mimetype=False):
    repair = False
    try:
        with zipfile.ZipFile(path) as z:
            entries = z.infolist()
            names = set()
            normalized_names = set()
            if not entries or len(entries)>5000 or sum(i.file_size for i in entries)>MAX_EXPANDED:
                raise ProviderError("archive_limit")
            for i in entries:
                p = PurePosixPath(i.filename)
                if i.flag_bits & 1:
                    raise ProviderError("encrypted_archive_unsupported")
                canonical=p.as_posix()
                mode=stat.S_IFMT(i.external_attr>>16) if i.create_system==3 else 0
                if (p.is_absolute() or not p.parts or any(part in ("",".","..") for part in i.filename.rstrip("/").split("/"))
                        or chr(92) in i.filename or ":" in i.filename or i.filename in names
                        or canonical in normalized_names or mode not in (0,stat.S_IFREG,stat.S_IFDIR)
                        or (mode==stat.S_IFDIR and not i.is_dir())):
                    raise ProviderError("unsafe_archive")
                names.add(i.filename)
                normalized_names.add(canonical)
            if fmt == "epub":
                if any(n.lower() in ("meta-inf/encryption.xml","meta-inf/rights.xml","meta-inf/license.lcpl") for n in names):
                    raise ProviderError("encrypted_epub_unsupported")
                if "META-INF/container.xml" not in names:
                    raise ProviderError("epub_missing_container")
                if "mimetype" not in names:
                    if not repair_mimetype:
                        raise ProviderError("epub_missing_mimetype")
                    repair = True
                else:
                    entry=z.getinfo("mimetype")
                    if entry.file_size>128:
                        raise ProviderError("epub_wrong_mimetype")
                    mime=z.read(entry)
                    if mime!=b"application/epub+zip":
                        if not repair_mimetype or mime.strip(b" \t\r\n")!=b"application/epub+zip":
                            raise ProviderError("epub_wrong_mimetype")
                        repair = True
                if repair:
                    # Only repair an existing conventional, unprotected EPUB package.
                    try:
                        container=metadata.xml(z,"META-INF/container.xml")
                        if container.tag!=metadata.CONTAINER+"container":
                            raise ValueError()
                        rootfile=container.find(".//"+metadata.CONTAINER+"rootfile")
                        if rootfile is None or rootfile.get("media-type")!="application/oebps-package+xml":
                            raise ValueError()
                        package=metadata.xml(z,rootfile.get("full-path",""))
                        if package.tag!=metadata.OPF+"package" or package.find(metadata.OPF+"metadata") is None:
                            raise ValueError()
                        manifest=package.find(metadata.OPF+"manifest")
                        spine=package.find(metadata.OPF+"spine")
                        if manifest is None or spine is None or not manifest.findall(metadata.OPF+"item") or not spine.findall(metadata.OPF+"itemref"):
                            raise ValueError()
                        ids={i.get("id") for i in manifest.findall(metadata.OPF+"item") if i.get("id") and i.get("href")}
                        if any(i.get("idref") not in ids for i in spine.findall(metadata.OPF+"itemref")):
                            raise ValueError()
                    except Exception:
                        raise ProviderError("epub_invalid_package") from None
            elif fmt == "cbz" and not any(n.lower().endswith((".jpg",".jpeg",".png",".webp",".gif")) for n in names):
                raise ProviderError("invalid_cbz")
            for i in entries:
                check()
                if not i.is_dir():
                    with z.open(i) as f:
                        while f.read(65536):
                            check()
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError, OSError):
        raise ProviderError("invalid_archive") from None
    return repair


def normalize_epub(path, check):
    """Fix only the MIME marker of a verified standard, unprotected EPUB."""
    if not validate(path,"epub",check,repair_mimetype=True):
        return False
    temp=None
    try:
        with tempfile.NamedTemporaryFile(dir=Path(path).parent,prefix=".mime-",delete=False) as f:
            temp=Path(f.name)
        with zipfile.ZipFile(path) as src, zipfile.ZipFile(temp,"w") as dst:
            dst.writestr("mimetype",b"application/epub+zip",compress_type=zipfile.ZIP_STORED)
            for info in src.infolist():
                check()
                if info.filename=="mimetype":
                    continue
                with src.open(info) as inp, dst.open(copy.copy(info),"w") as out:
                    shutil.copyfileobj(inp,out,65536)
        if temp.stat().st_size>MAX_BYTES:
            raise ProviderError("file_too_large")
        validate(temp,"epub",check)
        os.replace(temp,path)
        return True
    except (OSError,zipfile.BadZipFile,RuntimeError,NotImplementedError):
        raise ProviderError("invalid_archive") from None
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


class Worker:
    def __init__(self, db_path, fetcher=fetch):
        self.db = db_path
        self.fetcher = fetcher
        self.results = db_path.parent / "results"
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.loop, daemon=True)

    def start(self):
        self.results.mkdir(mode=0o700,exist_ok=True)
        queue.recover(self.db)
        self.thread.start()

    def close(self):
        self.stop.set()
        if self.thread.is_alive():
            self.thread.join(timeout=12)

    def loop(self):
        while not self.stop.is_set():
            try:
                if not self.run_once():
                    self.stop.wait(1)
            except Exception:
                LOG.exception("Queue worker failure")
                self.stop.wait(3)

    def run_once(self):
        providers = ('direct',) + (('yandex',) if yandex.enabled() else ())
        job = queue.claim(self.db,providers,include_local=True)
        if not job:
            return False
        jid = job["id"]
        part=None
        final=None
        last_tick=time.monotonic()

        def tick(force=False):
            nonlocal last_tick
            now=time.monotonic()
            delta=int((now-last_tick)*1000)
            if delta>=10000 or force and delta>0:
                queue.add_elapsed(self.db,jid,delta)
                last_tick=now

        def check():
            tick()
            try:
                active=queue.get(self.db,jid)["status"]=="running"
            except Exception:
                active=False
            if self.stop.is_set() or not active:
                raise Interrupted()

        try:
            storage.directory(self.db,job["work_dir"],required=True)
            storage.directory(self.db,job["result_dir"],required=True)
            part=storage.work_file(self.db,job)
            final=storage.result_file(self.db,job)
            progress.begin(part)
            check()
            if job.get("restart_pending") and resume_cache.eligible(job):
                resume_cache.remove(part)
                queue.clear_restart(self.db,jid)
            part.unlink(missing_ok=True)
            final.unlink(missing_ok=True)
            limits=audio_limits.load(self.db) if job["format"] in prepare_audio.FORMATS else None
            if job.get("source_job_id"):
                parent=queue.get(self.db,job["source_job_id"])
                source=storage.result_file(self.db,parent)
                if parent["status"]!="completed" or not source.is_file() or source.is_symlink() or source.stat().st_size!=parent["size_bytes"]:
                    raise prepare_audio.AudioError("audio_invalid_input")
                size=audio_assets.process(source,parent["format"],part,job["format"],job["audio_bitrate"],job["audio_vbr"],check,limits=limits)
            elif job["provider"]=="yandex":
                if not yandex.accepts_format(job["source_url"],job["format"]):
                    raise ProviderError("unsupported_format")
                if job["format"] in prepare_audio.FORMATS:
                    size=yandex.fetch(job["source_url"],part,check,job["format"],job["audio_quality"],job["audio_bitrate"],job["audio_vbr"],limits=limits)
                else:
                    size=yandex.fetch(job["source_url"],part,check)
            else:
                check_reference(job["source_url"])
                if job["format"] not in FORMATS:
                    raise ProviderError("unsupported_format")
                if job.get("catalog_id"):
                    from server import opds
                    catalog=opds.saved_catalogs(self.db).get(job["catalog_id"])
                    if not catalog or not opds.authenticated(catalog):
                        raise ProviderError("catalog_auth_missing")
                    opds.auth_headers(catalog,job["source_url"])
                    size=fetch(job["source_url"],part,check,catalog=catalog)
                else:
                    size = self.fetcher(job["source_url"],part,check)
            progress.update(part,{"stage":"validating","bytes_done":size})
            if job["format"] in prepare_audio.FORMATS:
                prepare_audio.validate(part,job["format"],check,limits=limits)
                details=prepare_audio.read_tags(part,job["format"])
            else:
                validate(part,job["format"],check)
                details = metadata.read_epub(part) if job["format"]=="epub" else metadata.read_cbz(part)
            check()
            check()
            storage.publish(part,final,check)
            tick(True)
            if not queue.finish(self.db,jid,"completed",size,metadata=details,audio_result=progress.audio_result(part)):
                final.unlink(missing_ok=True)
        except Interrupted:
            tick(True)
            queue.finish(self.db,jid,"queued")
        except (ProviderError,yandex.AdapterError,prepare_audio.AudioError,storage.StorageError) as exc:
            LOG.warning("Job %s rejected: %s",jid,str(exc))
            tick(True)
            queue.finish(self.db,jid,"failed",error=str(exc))
        except Exception:
            LOG.exception("Direct job failed")
            tick(True)
            queue.finish(self.db,jid,"failed",error="transfer_failed")
        finally:
            if part is not None:
                part.unlink(missing_ok=True)
                progress.end(part)
            try:
                state=queue.get(self.db,jid)["status"]
            except Exception:
                state=None
            if state in ("completed","canceled"):
                resume_cache.cleanup_job(self.db,job)
        return True
