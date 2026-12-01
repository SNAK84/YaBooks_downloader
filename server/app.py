"""Server foundation with local administrator authentication."""
import os
import json
import sqlite3
import logging
from contextlib import asynccontextmanager, closing
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, Field
from server import auth, queue, engine, opds, metadata, covers, profiles, integration, yandex, yandex_oauth, audio_limits, storage, export_naming
from server.dashboard import DASHBOARD
from server import yandex_search
from server.layout import UI_CSS, UI_JS
from server import brand
from server.user_ui import USERS_ADMIN, ADMIN_SETUP
from typing import Literal
from urllib.parse import urlsplit, urlunsplit
from pydantic import field_validator, model_validator
from fastapi import Query
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, FileResponse, Response

VERSION = "2.0.0-alpha.34.3"
SCHEMA_VERSION = 14
LOG = logging.getLogger(__name__)


def database_busy(exc):
    code = getattr(exc, "sqlite_errorcode", None)
    if isinstance(code, int):
        return (code & 255) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
    return str(exc).lower() in ("database is locked", "database table is locked", "database schema is locked")


def connect(path: Path):
    return sqlite3.connect(path, timeout=5)


def initialize(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, SCHEMA_VERSION):
            raise RuntimeError("Unsupported database schema")
        db.execute("CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        db.execute("INSERT OR IGNORE INTO metadata VALUES (?, ?)", ("instance_id", str(uuid4())))
        auth.migrate(db)
        queue.migrate(db)
        opds.seed_catalogs(db)
        profiles.seed(db)
        integration.migrate(db)
        db.execute("PRAGMA user_version = 14")


def readiness(path: Path) -> bool:
    # mode=ro avoids creating a new empty database during a health check.
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            instance = db.execute("SELECT value FROM metadata WHERE key = 'instance_id'").fetchone()
            return version == SCHEMA_VERSION and bool(instance and instance[0])
    except (sqlite3.Error, OSError):
        return False


COOKIE = "yabooks_session"


class Credentials(BaseModel):
    username: str = Field(max_length=64)
    password: str = Field(max_length=128)

    @field_validator("username","password")
    @classmethod
    def valid_unicode(cls,value):
        try:
            value.encode("utf-8")
        except UnicodeError:
            raise ValueError("Invalid text") from None
        return value


class CatalogConfig(BaseModel):
    id: str = Field(min_length=1,max_length=40)
    name: str = Field(min_length=1,max_length=100)
    url: str = Field(min_length=1,max_length=4096)
    search_template: str = Field(default="",max_length=4096)
    auth_type: Literal["none","basic","bearer","api_key"] = "none"
    auth_user: str = Field(default="",max_length=256)
    auth_secret: str = Field(default="",max_length=2048)


class CatalogSettings(BaseModel):
    items: list[CatalogConfig] = Field(max_length=20)


class YandexInspect(BaseModel):
    source_url: str = Field(min_length=1,max_length=2048)


class NewJob(BaseModel):
    source_url: str = Field(min_length=1, max_length=2048)
    title: str = Field(default="", max_length=300)
    format: Literal["epub", "cbz", "m4a", "mp3", "m4b"]
    provider: Literal["pending", "direct", "yandex"] = "pending"
    export_authorized: bool = False
    audio_quality: Literal["max","min"] = "max"
    audio_bitrate: Literal[0,64,96,128,160,192,256,320] = 0
    audio_vbr: Literal["off","highest","high","balanced","compact","smallest"] = "off"
    profile_id: str | None = Field(default=None, max_length=40)
    catalog_id: str = Field(default="",max_length=40)

    @model_validator(mode="after")
    def audio_encoding(self):
        if self.audio_vbr!="off" and (self.audio_bitrate or self.format not in ("m4a","mp3","m4b")):
            raise ValueError("VBR requires an audio format and no fixed bitrate")
        return self

    @field_validator("source_url")
    @classmethod
    def public_reference(cls, value):
        value = value.strip()
        if any(ord(c) < 33 or ord(c) == 127 for c in value) or "\\" in value:
            raise ValueError("Invalid URL")
        try:
            url = urlsplit(value)
            if url.scheme != "https" or not url.hostname or url.username or url.password or url.fragment or url.port not in (None, 443):
                raise ValueError("HTTPS URL without credentials or fragment required")
            if url.query:
                # A reader link is normalized by create_job for Yandex only.
                # Direct downloads still undergo the stricter direct URL policy.
                try:
                    _,_,changed=yandex.inspection_reference(value)
                except yandex.AdapterError:
                    changed=False
                if not changed:
                    engine.check_reference(value)
            return urlunsplit(("https", url.netloc.lower(), url.path or "/", url.query, ""))
        except (ValueError, engine.ProviderError):
            raise ValueError("Invalid or disallowed HTTPS URL parameters") from None


class ConvertAudio(BaseModel):
    format: Literal["m4a","mp3","m4b"]
    audio_bitrate: Literal[0,64,96,128,160,192,256,320] = 0
    audio_vbr: Literal["off","highest","high","balanced","compact","smallest"] = "off"

    @model_validator(mode="after")
    def check_options(self):
        if self.audio_bitrate and self.audio_vbr!="off":
            raise ValueError("Choose fixed bitrate or VBR")
        return self


class DeleteJob(BaseModel):
    confirm: Literal[True]


def page(body):
    return HTMLResponse("""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>""" + brand.NAME + """</title><link rel="icon" type="image/svg+xml" href="/favicon.svg">
<style>:root{color-scheme:light dark;font-family:system-ui}body{max-width:720px;margin:48px auto;padding:0 20px}section{border:1px solid #8886;border-radius:12px;padding:24px}label{display:block;margin:12px 0 4px}input,button{font:inherit;padding:9px;border-radius:6px;border:1px solid #888}button{cursor:pointer;margin-top:12px}small{opacity:.7}
body:has(.workspace){max-width:1280px;margin:24px auto}
body:has(.workspace)>section{padding:0;border:0}
.workspace{--line:#8885;--panel:light-dark(#fff,#20242c);--muted:light-dark(#eef1f6,#191c22);--accent:light-dark(#1855ac,#91baff)}
.workspace [hidden]{display:none!important}
.workspace .toolbar{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
.workspace .layout{display:grid;grid-template-columns:190px minmax(0,1fr);gap:20px;align-items:start}
.workspace nav{display:grid;gap:6px;position:sticky;top:16px}
.workspace button,.workspace select,.workspace input{font:inherit;border:1px solid var(--line);border-radius:8px;padding:10px 12px;background:var(--panel);color:inherit;max-width:100%;box-sizing:border-box}
.workspace button{margin:4px 5px 4px 0;cursor:pointer}
.workspace button:hover:not(:disabled){border-color:var(--accent)}
.workspace button:disabled{opacity:.45;cursor:default}
.workspace nav button{text-align:left;margin:0}
.workspace nav button[aria-current="page"],.workspace .primary{background:var(--accent);color:light-dark(white,#111827);border-color:transparent}
.workspace section,.workspace .panel{background:var(--panel);padding:18px;border:1px solid var(--line);border-radius:12px;margin:10px 0;min-width:0}
.workspace h2,.workspace h3{margin:0 0 12px}
.workspace p{margin:10px 0;overflow-wrap:anywhere}
.workspace #books{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,290px),1fr));gap:12px}
.workspace #books section{margin:0}
.workspace #jobs section{display:flow-root}
.workspace #jobs img{float:left;margin:0 16px 10px 0!important}
.workspace .status{display:inline-block;background:var(--muted);border-radius:6px;padding:5px 9px}
.workspace .status[data-state="completed"]{color:light-dark(#166534,#86efac)}
.workspace .status[data-state="failed"]{color:light-dark(#b91c1c,#fca5a5)}
.workspace .status[data-state="running"]{color:var(--accent)}
.workspace #msg:empty,.workspace #bulkmsg:empty{display:none}
.workspace #msg{padding:10px;background:var(--muted);border-radius:8px}
.workspace #query{width:min(100%,420px)}
.workspace strong,.workspace small{overflow-wrap:anywhere}
@media(max-width:740px){body:has(.workspace){margin:12px auto;padding:0 12px}.workspace .layout{display:block}.workspace nav{position:static;display:flex;flex-wrap:wrap;margin-bottom:12px}.workspace nav button{flex:1 1 100px;text-align:center}.workspace section,.workspace .panel{padding:12px}.workspace #jobs img{max-width:80px!important}}

.workspace{--panel:light-dark(#fff,#20242c);--muted:light-dark(#f2f5f9,#181c23);--accent:light-dark(#215eb3,#9cc4ff)}
body:has(.workspace){max-width:1380px;margin:20px auto}
body:has(.workspace)>h1{font-size:23px;margin:0 0 2px;letter-spacing:-.4px}
body:has(.workspace)>small{font-size:12px}
.workspace .toolbar{margin:18px 0 12px;padding:0 0 14px;border-bottom:1px solid var(--line)}
.workspace .toolbar h2{font-size:24px;margin:0}
.workspace .toolbar p{margin:4px 0 0}
.workspace .muted{opacity:.72;font-size:.88rem}
.workspace .layout{grid-template-columns:220px minmax(0,1fr);gap:24px}
.workspace nav{gap:4px}
.workspace nav button{border:0;background:transparent;padding:12px 10px;display:flex;align-items:center;gap:10px}
.workspace nav button span{width:20px;text-align:center;font-size:1.15em}
.workspace .navlabel{padding:10px 10px 4px;font-size:11px;letter-spacing:.08em}

.workspace summary{cursor:pointer}
.workspace .sourcehead,.workspace .inputrow,.workspace .submitrow,.workspace .jobtools,.workspace .filterrow,.workspace .jobactions,.workspace .pager{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.workspace .sourcehead,.workspace .jobtools,.workspace .submitrow{justify-content:space-between}
.workspace .inputrow input{flex:1 1 270px;min-width:0}
.workspace .inputrow button{flex:0 0 auto}
.workspace .step{margin:20px 0 8px;padding-top:14px;border-top:1px solid var(--line)}
.workspace .fieldgrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,210px),1fr));gap:8px 14px}
.workspace #storageform .widefield{grid-column:1/-1}
.workspace .folderfield{display:flex;align-items:center;gap:8px}.workspace .folderfield input{flex:1;min-width:0}.workspace .folderfield button{flex:none}
.workspace #folderdialog{box-sizing:border-box;width:min(720px,calc(100vw - 24px));max-height:88dvh;overflow:auto;border:1px solid var(--line);border-radius:14px;background:var(--panel);color:inherit;padding:18px}
.workspace #folderdialog::backdrop{background:rgba(0,0,0,.65)}
.workspace #folderdialog .folderheading,.workspace #folderdialog .foldertoolbar,.workspace #folderdialog .folderfooter{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.workspace #folderdialog .folderheading,.workspace #folderdialog .folderfooter{justify-content:space-between}
.workspace #folderdialog .folderheading h3{margin:0}.workspace #folderdialog .folderheading p{margin:4px 0}
.workspace #folderdialog .foldertoolbar{margin:8px 0}.workspace #folderdialog .foldertoolbar input{flex:1;min-width:100px}
.workspace #folderdialog [hidden]{display:none!important}.workspace #folderdialog #folderfilter{width:100%;margin:4px 0;box-sizing:border-box}
.workspace .folderitems{min-height:110px;max-height:35dvh;overflow:auto;border-block:1px solid var(--line);padding:4px 0}
.workspace .folderrow{display:flex;align-items:center;width:100%;gap:10px;text-align:left;border:0;background:transparent;margin:0;padding:10px;border-radius:6px;box-sizing:border-box}
.workspace .folderrow:hover,.workspace .folderrow:focus-visible{background:var(--muted)}.workspace .folderrow small{opacity:.7;overflow-wrap:anywhere;max-width:45%}.workspace .foldername{flex:1;min-width:0;overflow-wrap:anywhere}
.workspace .foldericon{flex:none}.workspace .folderfooter{margin-top:12px}.workspace #folderselected{overflow-wrap:anywhere;flex:1;min-width:100px}.workspace .sr-only{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
@media(max-width:600px){.workspace #folderdialog{padding:12px}.workspace .folderrow{gap:6px}.workspace .folderfooter button{width:100%}}
.workspace .fieldgrid label select,.workspace .fieldgrid label input:not([type=checkbox]),.workspace #audiopreset{display:block;width:100%;margin-top:5px}
.workspace .advanced{font-size:.9rem;margin:10px 0;color:inherit}
.workspace .advanced summary{opacity:.8}
.workspace .submitrow{border-top:1px solid var(--line);margin-top:18px;padding-top:10px}
.workspace .submitrow label{flex:1 1 260px;margin:0;font-size:.9rem}
.workspace .stats{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px;margin:8px 0 14px}
.workspace .stat{display:grid;text-align:left;gap:2px;margin:0;background:var(--muted)}
.workspace .stat strong{font-size:1.5rem;font-variant-numeric:tabular-nums}
.workspace .stat span{font-size:.8rem;opacity:.8}
.workspace .stat[aria-pressed="true"]{border-color:var(--accent)}
.workspace .filterrow label{margin:0}
.workspace .filterrow #count{margin-left:auto}
.workspace #jobs .jobcard{display:grid;grid-template-columns:88px minmax(0,1fr);gap:16px;padding:14px;margin:10px 0;border-radius:10px}
.workspace .jobart{position:relative;width:88px;height:118px;background:var(--muted);border-radius:8px;display:grid;place-items:center;overflow:hidden;font-size:12px;opacity:.95}
.workspace #jobs .jobart img{position:absolute;inset:0;float:none;width:100%;height:100%;max-width:none!important;max-height:none;object-fit:contain;margin:0!important;border-radius:0;background:var(--muted)}
.workspace .jobbody{min-width:0}
.workspace .jobtitle{display:block;font-size:1.06rem;margin:0 0 4px}
.workspace .jobbody p{margin:6px 0;font-size:.9rem}
.workspace .jobbody .status{font-size:.85rem}
.workspace .jobactions{margin-top:10px}
.workspace .downloadbutton{display:inline-block;background:var(--accent);color:light-dark(white,#111827);border-radius:8px;padding:10px 12px;text-decoration:none;font-size:.9rem}
.workspace .danger{color:light-dark(#a51c30,#ffb1b8)}
.workspace .audioresult{margin:12px 0;background:var(--muted);border-radius:8px;overflow:hidden}
.workspace .audioresult>summary{display:flex;align-items:center;gap:8px;list-style:none;padding:10px 12px;font-size:.87rem;cursor:pointer}
.workspace .audioresult>summary::-webkit-details-marker{display:none}
.workspace .audioresult>summary::before{content:'›';font-size:1.2em;line-height:1;flex:none;transition:transform .15s}
.workspace .audioresult[open]>summary::before{transform:rotate(90deg)}
.workspace .audioresult>summary:focus-visible{outline:2px solid var(--accent);outline-offset:-2px;border-radius:8px}
.workspace .audioresulttitle{font-weight:600;flex:1;min-width:0}
.workspace .audioresultchange{font-weight:600;font-variant-numeric:tabular-nums;flex:none}
.workspace .audioresultchange[data-tone="saving"]{color:light-dark(#166534,#86efac)}
.workspace .audioresultchange[data-tone="growth"]{color:light-dark(#92400e,#fcd69a)}
.workspace .audioresult[open] .audioresultgrid{border-top:1px solid var(--line);padding:12px 14px}
@media(max-width:450px){.workspace .audioresult>summary{flex-wrap:wrap}.workspace .audioresultchange{margin-left:auto}}
.workspace .audioresultgrid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px}
.workspace .audioresultmetric{min-width:0;display:grid;align-content:start;gap:4px;padding-inline-start:12px;border-inline-start:1px solid var(--line)}
.workspace .audioresultmetric:first-child{padding-inline-start:0;border:0}
.workspace .audioresultmetric span,.workspace .audioresultmetric small{font-size:.76rem;opacity:.72}
.workspace .audioresultmetric strong{font-size:1.04rem;line-height:1.3;font-variant-numeric:tabular-nums}
.workspace .audioresultmetric strong[data-tone="saving"]{color:light-dark(#166534,#86efac)}
.workspace .audioresultmetric strong[data-tone="growth"]{color:light-dark(#92400e,#fcd69a)}
.workspace .jobactions{gap:8px}.workspace .jobactions button{margin:0;font-size:.9rem}
.workspace .jobactionpanel{background:var(--muted);border-radius:8px;padding:12px;margin-top:10px}
.workspace .jobtechgrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,125px),1fr));gap:12px;margin:0}
.workspace .jobtechgrid dt{font-size:.78rem;opacity:.72}.workspace .jobtechgrid dd{margin:4px 0 0;font-weight:600;font-size:.9rem}
.workspace .jobconvertfields{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,180px),1fr));gap:10px;margin:10px 0}
.workspace .jobconvertfields label{font-size:.85rem}.workspace .jobconvertfields select{display:block;width:100%;margin-top:5px}
.workspace .jobmore{margin:12px 0 0;border-top:1px solid var(--line);padding-top:8px;font-size:.85rem}
.workspace .jobmore summary{display:flex;align-items:center;gap:9px;min-height:28px;width:fit-content;color:var(--accent);list-style:none;padding:2px 6px;border-radius:5px}
.workspace .jobmore summary::-webkit-details-marker{display:none}
.workspace .jobmore summary::before{content:'›';font-size:1.2em;line-height:1;transition:transform .15s}
.workspace .jobmore[open] summary::before{transform:rotate(90deg)}
.workspace .jobmore summary:hover{background:var(--muted)}
.workspace .jobsource{padding:8px 6px 4px;overflow-wrap:anywhere}.workspace .jobsource small{display:block;margin-bottom:4px}
@media(max-width:1000px){.workspace .audioresultgrid{grid-template-columns:repeat(2,minmax(0,1fr));row-gap:14px}.workspace .audioresultmetric:nth-child(odd){padding-inline-start:0;border:0}}
@media(max-width:450px){.workspace .audioresultgrid{grid-template-columns:1fr}.workspace .audioresultmetric{border:0;padding:0}.workspace .audioresultmetric:not(:first-child){border-top:1px solid var(--line);padding-top:8px}.workspace .jobactions>*{max-width:100%;box-sizing:border-box}}
.workspace .empty{text-align:center;padding:35px 12px;color:inherit}
.workspace .pager{justify-content:flex-end}
.workspace .profilecard{border:1px solid var(--line);border-radius:8px;padding:12px;margin:8px 0;background:var(--muted)}
 .workspace .profilecard summary{overflow-wrap:anywhere}.workspace .profilecard summary strong{margin-right:12px}.workspace .profilecard summary small{display:block;margin-left:17px;margin-top:3px;opacity:.75}.workspace .profilecard .widefield{grid-column:1/-1}.workspace .profilecard .fieldgrid{margin-top:10px}.workspace .profilecard input:not([type=checkbox]){display:block;width:100%;margin-top:5px}.workspace .subtle{font-size:.85rem;color:var(--accent);border:0;background:transparent}
@media(max-width:740px){.workspace .layout{display:block}.workspace nav .navlabel{display:none}.workspace nav button{flex:1 1 135px}.workspace #jobs .jobcard{grid-template-columns:64px minmax(0,1fr);gap:10px;padding:10px}.workspace .jobart{width:64px;height:86px}.workspace .inputrow button{width:100%}.workspace .stats{gap:5px}.workspace .stat{padding:8px}}
.workspace nav a{font:inherit;display:flex;align-items:center;gap:10px;padding:12px 10px;border-radius:8px;color:inherit;text-decoration:none;box-sizing:border-box;min-width:0}.workspace nav a span{width:20px;text-align:center;font-size:1.15em;flex:none}.workspace nav a:hover{background:var(--muted)}.workspace nav a[aria-current="page"]{background:var(--accent);color:light-dark(white,#111827)}.workspace nav a:focus-visible,.workspace button:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.workspace .userspage{min-width:0}.workspace .userspage .fieldgrid>div{min-width:0}.workspace .userspage input{width:100%;min-width:0;font-size:16px;min-height:44px}.workspace .userspage button{min-height:44px;margin:0;white-space:normal;overflow-wrap:anywhere}.workspace .passwordrow{display:flex;gap:8px;align-items:center;margin-top:5px}.workspace .passwordrow input{flex:1;min-width:0}.workspace .passwordtoggle{flex:none}.workspace .passwordrules{list-style:none;padding:0;margin:10px 0;display:grid;gap:5px;font-size:.86rem}.workspace .passwordrules li{display:flex;align-items:center;gap:7px;overflow-wrap:anywhere}.workspace .passwordrules li[data-ok="true"]{color:light-dark(#166534,#86efac)}.workspace .rulemark{width:16px;flex:none;text-align:center}
.workspace .usercard{border:1px solid var(--line);border-radius:10px;background:var(--panel);padding:14px;margin:10px 0;min-width:0}.workspace .userhead{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap}.workspace .username{min-width:0;overflow-wrap:anywhere}.workspace .username small{display:block;margin-top:3px}.workspace .useractions{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,160px),1fr));gap:8px;margin-top:12px}.workspace .userpasswordform{margin-top:10px;padding:12px;background:var(--muted);border-radius:8px}.workspace .userpasswordform>button{margin-top:8px}.workspace .userspage .advanced summary{padding:10px 0}
@media(max-width:740px){body:has(.workspace){margin:12px auto;padding:0 12px}.workspace nav a{flex:1 1 135px;min-height:44px}.workspace .userspage .fieldgrid{grid-template-columns:1fr}.workspace .userspage .submitrow button{width:100%}.workspace .userspage .useractions{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(max-width:420px){.workspace .userspage .useractions{grid-template-columns:1fr}.workspace .userspage .usercard{padding:10px}.workspace .userspage .userpasswordform{padding:10px}.workspace .toolbar h2{font-size:21px}}
.login-password{display:flex;gap:8px;align-items:center}.login-password input{flex:1;min-width:0;font-size:16px}.login-password button{margin:0;min-height:44px;flex:none}
""" + UI_CSS + """</style>
<script>""" + UI_JS + """</script>
</head><body><h1 class="loginbrand" aria-label="Nyxor BookFetch">""" + brand.lockup() + """</h1><small>2.0.0-alpha.34.3 · BRAND-003</small><section>""" + body + "</section></body></html>")


def create_app(data_dir: Path | None = None, secure_cookie: bool | None = None) -> FastAPI:
    db_path = (data_dir if data_dir is not None else Path(os.environ.get("YABOOKS_DATA_DIR", "/data"))) / "yabooks.sqlite3"
    secure = secure_cookie if secure_cookie is not None else os.environ.get("YABOOKS_SECURE_COOKIE", "0") == "1"
    oauth_flow=yandex_oauth.DeviceFlow()
    implicit_flow=yandex_oauth.ImplicitFlow()
    callback_flow=yandex_oauth.CallbackFlow()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        lock_fd=engine.acquire_instance_lock(db_path)
        worker=None
        try:
            initialize(db_path)
            worker=engine.Worker(db_path)
            worker.start()
            yield
        finally:
            if worker is not None:
                worker.close()
            if worker is None or not worker.thread.is_alive():
                os.close(lock_fd)
            else:
                # A blocked I/O operation may outlive the bounded shutdown.
                # Keep the OS lock until process exit rather than permit overlap.
                LOG.warning("Worker still stopping; retaining instance lock until process exit")

    app = FastAPI(title=brand.NAME, version=VERSION, lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request,exc):
        # Pydantic error payloads can contain passwords, tokens, OPDS secrets
        # and submitted objects. Never serialize them into HTTP responses.
        return JSONResponse({"detail":"invalid_request"},status_code=422)

    @app.exception_handler(storage.StorageError)
    async def storage_error(request,exc):
        return JSONResponse({"detail":str(exc)},status_code=409)

    @app.exception_handler(sqlite3.OperationalError)
    async def database_error(request, exc):
        if not database_busy(exc):
            LOG.error("Unexpected SQLite operation failure", exc_info=exc)
            return JSONResponse({"detail":"database_error"}, status_code=500)
        LOG.warning("SQLite temporarily busy: %s %s", request.method, request.url.path)
        return JSONResponse({"detail":"database_busy"}, status_code=503, headers={"Retry-After":"3"})

    @app.middleware("http")
    async def headers(request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; img-src 'self' https://api.bookmate.ru/assets/ https://api.bookmate.yandex.net/assets/; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
        return response

    def require(request):
        principal=auth.valid(db_path, request.cookies.get(COOKIE))
        if not principal:
            raise HTTPException(401, "Authentication required")
        return principal

    def require_admin(request):
        principal=require(request)
        if principal["role"]!="admin":
            raise HTTPException(403,"Administrator required")
        return principal

    def require_json(request):
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            raise HTTPException(415, "JSON required")
        if request.headers.get("sec-fetch-site") in ("cross-site", "same-site"):
            raise HTTPException(403, "Cross-origin request rejected")

    @app.get("/favicon.svg",include_in_schema=False)
    def favicon():
        return Response(brand.ICON,media_type="image/svg+xml")

    @app.get("/brand/logo-light.svg",include_in_schema=False)
    def light_logo():
        return Response(brand.LOGOS["light"],media_type="image/svg+xml")

    @app.get("/brand/logo-dark.svg",include_in_schema=False)
    def dark_logo():
        return Response(brand.LOGOS["dark"],media_type="image/svg+xml")

    @app.get("/api/v1/health")
    def health():
        if not readiness(db_path):
            raise HTTPException(status_code=503, detail="Database unavailable")
        return {"status": "ok", "version": VERSION, "database": "ready"}

    @app.get("/api/v1/info")
    def info(request: Request):
        require(request)
        return {"name": brand.NAME, "version": VERSION,
                "features": {"downloads": True, "queue": True, "authentication": True, "bookorbit": integration.export_dir(db_path) is not None or integration.audio_export_dir(db_path) is not None}}

    @app.post("/api/v1/auth/login")
    def login(request: Request, credentials: Credentials):
        require_json(request)
        token, status = auth.login(db_path, credentials.username, credentials.password)
        if not token:
            return JSONResponse({"detail": "Too many attempts" if status == 429 else "Invalid credentials"}, status_code=status)
        oauth_flow.cancel(request.cookies.get(COOKIE) or "")
        implicit_flow.cancel(request.cookies.get(COOKIE) or "")
        callback_flow.cancel(request.cookies.get(COOKIE) or "")
        auth.revoke(db_path, request.cookies.get(COOKIE))
        response = JSONResponse({"username": credentials.username})
        response.set_cookie(COOKIE, token, max_age=auth.SESSION_SECONDS, httponly=True,
                            secure=secure, samesite="strict", path="/")
        return response

    @app.get("/api/v1/auth/me")
    def me(request: Request):
        return require(request)

    @app.post("/api/v1/auth/logout")
    def logout(request: Request):
        require_json(request)
        callback_flow.cancel(request.cookies.get(COOKIE) or "")
        implicit_flow.cancel(request.cookies.get(COOKIE) or "")
        oauth_flow.cancel(request.cookies.get(COOKIE) or "")
        auth.revoke(db_path, request.cookies.get(COOKIE))
        response = JSONResponse({"status": "ok"})
        response.delete_cookie(COOKIE, path="/", secure=secure, httponly=True, samesite="strict")
        return response

    @app.get("/api/v1/downloads")
    def jobs(request: Request, status: Literal["queued", "paused", "canceled", "running", "completed", "failed"] | None = None,
             limit: int = Query(25, ge=1, le=100), offset: int = Query(0, ge=0), scope: Literal["all","active","history"] = "all"):
        require(request)
        return queue.list_jobs(db_path, status, limit, offset, scope)

    @app.post("/api/v1/downloads", status_code=201)
    def add_job(request: Request, job: NewJob):
        require(request)
        require_json(request)
        return create_job(job)

    def create_job(job, external=False, batch_id="", skip_completed=False):
        if job.provider=="yandex":
            if external or not job.export_authorized or job.format not in ("epub","cbz","m4a","mp3","m4b") or not yandex.enabled() or not yandex.configured():
                raise HTTPException(422,"Yandex source unavailable or export not authorized")
            try:
                normalized,serial,changed=yandex.inspection_reference(job.source_url)
                if serial:
                    job.source_url="https://books.yandex.ru/serials/"+yandex.reference(normalized)
                elif changed:
                    job.source_url=normalized
                if not yandex.accepts_format(job.source_url,job.format):
                    raise yandex.AdapterError("yandex_invalid_reference")
            except yandex.AdapterError:
                raise HTTPException(422,"Invalid Yandex book URL") from None
        if job.catalog_id:
            if external or job.provider!="direct":
                raise HTTPException(422,"Invalid catalog job")
            catalog=opds.saved_catalogs(db_path).get(job.catalog_id)
            if not catalog or not opds.authenticated(catalog):
                raise HTTPException(422,"catalog_auth_missing")
            try:
                opds.auth_headers(catalog,job.source_url)
            except engine.ProviderError as exc:
                raise HTTPException(422,str(exc)) from None
        preset = None
        if job.profile_id is not None:
            preset = next((p for p in profiles.load(db_path).items if p.id == job.profile_id), None)
            if preset is None:
                raise HTTPException(422, "Unknown profile")
            if job.provider != "direct" or job.format != preset.format:
                raise HTTPException(422, "Profile does not match source or format")
        if job.provider != "direct" and urlsplit(job.source_url).query:
            raise HTTPException(422, "URL parameters require direct provider")
        if job.provider == "direct":
            if job.format not in engine.FORMATS:
                raise HTTPException(422, "Direct provider supports EPUB and CBZ only")
            try:
                engine.check_reference(job.source_url)
            except engine.ProviderError:
                raise HTTPException(422, "Direct source not allowed") from None
        return queue.create(db_path, job.source_url, job.title.strip(), job.format, job.provider,
                            skip_completed=skip_completed or bool(preset and preset.skip_completed), integration=external,
                            audio_quality=job.audio_quality,audio_bitrate=job.audio_bitrate,batch_id=batch_id,audio_vbr=job.audio_vbr,catalog_id=job.catalog_id)

    @app.post("/api/v1/yandex/collection")
    def collection(request: Request, body: YandexInspect):
        require(request)
        require_json(request)
        try:
            return yandex.inspect_collection(body.source_url)
        except yandex.AdapterError as exc:
            raise HTTPException(422 if str(exc)=="yandex_invalid_reference" else 502,str(exc)) from None

    @app.post("/api/v1/yandex/batch",status_code=201)
    def add_batch(request: Request, body: list[NewJob]):
        require(request)
        require_json(request)
        if not 1<=len(body)<=200 or any(j.provider!="yandex" or not j.export_authorized or j.catalog_id or j.profile_id is not None for j in body):
            raise HTTPException(422,"Invalid batch")
        for j in body:
            try:
                normalized,serial,changed=yandex.inspection_reference(j.source_url)
                if serial:
                    j.source_url="https://books.yandex.ru/serials/"+yandex.reference(normalized)
                elif changed:
                    j.source_url=normalized
                if not yandex.accepts_format(j.source_url,j.format):
                    raise yandex.AdapterError("yandex_invalid_reference")
            except yandex.AdapterError:
                raise HTTPException(422,"Invalid Yandex book URL") from None
        if not yandex.enabled() or not yandex.configured():
            raise HTTPException(422,"Yandex source unavailable")
        bid=str(uuid4())
        added=0
        skipped=0
        for j in body:
            try:
                create_job(j,batch_id=bid,skip_completed=True)
                added+=1
            except HTTPException as exc:
                if exc.status_code!=409:
                    raise
                skipped+=1
        return {"batch_id":bid,"added":added,"skipped":skipped}

    @app.get("/api/v1/downloads/{job_id}")
    def job_info(request: Request, job_id: str):
        require(request)
        from server import progress
        return progress.attach(db_path,queue.get(db_path, job_id))

    @app.post("/api/v1/downloads/{job_id}/audio-convert",status_code=201)
    def audio_convert(request: Request,job_id: str,body: ConvertAudio):
        require(request)
        require_json(request)
        return queue.create_local(db_path,job_id,body.format,body.audio_bitrate,body.audio_vbr)

    @app.post("/api/v1/downloads/{job_id}/remove")
    def remove_job(request: Request,job_id: str,body: DeleteJob):
        require(request)
        require_json(request)
        return queue.delete_finished(db_path,job_id)

    @app.post("/api/v1/downloads/{job_id}/{action}")
    def change_job(request: Request, job_id: str, action: Literal["pause", "resume", "cancel", "retry", "restart"]):
        require(request)
        require_json(request)
        return queue.transition(db_path, job_id, action)

    @app.get("/api/v1/yandex/status")
    def yandex_status(request: Request):
        require(request)
        return {"enabled":yandex.enabled(),"configured":yandex.configured()}

    @app.get("/api/v1/yandex/callback/status")
    def callback_status(request: Request):
        require(request)
        return {"available":yandex_oauth.callback_available()}

    @app.post("/api/v1/yandex/callback/start")
    def callback_start(request: Request):
        require(request)
        require_json(request)
        try:
            oauth_flow.cancel()
            implicit_flow.cancel()
            return callback_flow.start(request.cookies.get(COOKIE))
        except yandex.AdapterError as exc:
            raise HTTPException(422,str(exc)) from None

    @app.get("/oauth/yandex/callback")
    def callback_landing():
        # The top-level cross-site GET may omit the Strict session cookie.
        # A same-origin POST after landing rechecks the local session and state.
        return HTMLResponse("""<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>BookFetch — подключение аккаунта</title><link rel="icon" type="image/svg+xml" href="/favicon.svg"></head><body><h2>Подключение аккаунта Яндекса</h2><p id="result" role="status">Завершаем авторизацию…</p><p><a href="/#settings">Вернуться в настройки</a></p><script>
const params=new URLSearchParams(location.search);
history.replaceState(null,'',location.pathname);
(async()=>{const out=document.getElementById('result');try{
 const states=params.getAll('state'),codes=params.getAll('code'),errors=params.getAll('error');
 if(states.length!==1||!((codes.length===1&&errors.length===0)||(codes.length===0&&errors.length===1)))throw Error();
 const data= codes.length?{state:states[0],code:codes[0]}:{state:states[0],error:errors[0]};
 const r=await fetch('/api/v1/yandex/callback/finish',{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
 if(r.ok){location.replace('/#settings');return}
 if(r.status===401){out.textContent='Локальная сессия завершена. Войдите в BookFetch и начните авторизацию заново.';return}
 const d=await r.json();const labels={oauth_denied:'Вход отменён или отклонён',oauth_expired:'Срок входа истёк',oauth_no_attempt:'Нет активного входа',oauth_client_rejected:'OAuth-клиент отклонён',oauth_invalid_response:'Некорректный ответ авторизации',oauth_callback_not_configured:'Callback не настроен',oauth_network:'Ошибка связи с Яндексом'};
 out.textContent=Object.hasOwn(labels,d.detail)?labels[d.detail]:'Не удалось получить токен. Начните вход заново.';
}catch{out.textContent='Не удалось завершить вход. Вернитесь в настройки и повторите авторизацию.'}})();
</script></body></html>""")

    @app.post("/api/v1/yandex/callback/finish")
    async def callback_finish(request: Request):
        require(request)
        require_json(request)
        body=bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body)>8192:
                raise HTTPException(413,"Request too large")
        try:
            from starlette.concurrency import run_in_threadpool
            return await run_in_threadpool(callback_flow.finish,request.cookies.get(COOKIE),json.loads(body))
        except (ValueError,UnicodeError):
            raise HTTPException(422,"oauth_invalid_response") from None
        except yandex.AdapterError as exc:
            raise HTTPException(422,str(exc)) from None

    @app.get("/api/v1/yandex/implicit/status")
    def implicit_status(request: Request):
        require(request)
        return {"available":yandex_oauth.implicit_available()}

    @app.post("/api/v1/yandex/implicit/start")
    def implicit_start(request: Request):
        require(request)
        require_json(request)
        try:
            oauth_flow.cancel()
            callback_flow.cancel()
            return implicit_flow.start(request.cookies.get(COOKIE))
        except yandex.AdapterError as exc:
            raise HTTPException(422,str(exc)) from None

    @app.post("/api/v1/yandex/implicit/finish")
    async def implicit_finish(request: Request):
        require(request)
        require_json(request)
        body=bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body)>12288:
                raise HTTPException(413,"Request too large")
        try:
            data=json.loads(body)
            if not isinstance(data,dict) or set(data)!={"result_url"}:
                raise ValueError()
            return implicit_flow.finish(request.cookies.get(COOKIE),data["result_url"])
        except (ValueError,UnicodeError):
            raise HTTPException(422,"oauth_invalid_response") from None
        except yandex.AdapterError as exc:
            raise HTTPException(422,str(exc)) from None

    @app.post("/api/v1/yandex/implicit/cancel")
    def implicit_cancel(request: Request):
        require(request)
        require_json(request)
        implicit_flow.cancel(request.cookies.get(COOKIE))
        return {"status":"canceled"}

    @app.get("/api/v1/yandex/oauth/status")
    def oauth_status(request: Request):
        require(request)
        return {"available":yandex_oauth.available()}

    @app.post("/api/v1/yandex/oauth/start")
    def oauth_start(request: Request):
        require(request)
        require_json(request)
        try:
            implicit_flow.cancel()
            callback_flow.cancel()
            return oauth_flow.start(request.cookies.get(COOKIE))
        except yandex.AdapterError as exc:
            raise HTTPException(422,str(exc)) from None

    @app.post("/api/v1/yandex/oauth/poll")
    def oauth_poll(request: Request):
        require(request)
        require_json(request)
        try:
            return oauth_flow.poll(request.cookies.get(COOKIE))
        except yandex.AdapterError as exc:
            raise HTTPException(422,str(exc)) from None

    @app.post("/api/v1/yandex/oauth/cancel")
    def oauth_cancel(request: Request):
        require(request)
        require_json(request)
        oauth_flow.cancel(request.cookies.get(COOKIE))
        return {"status":"canceled"}

    @app.post("/api/v1/yandex/token")
    async def yandex_token(request: Request):
        require(request)
        require_json(request)
        # Never return validation errors containing the submitted credential.
        body=bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body)>8192:
                raise HTTPException(413,"Request too large")
        try:
            data=json.loads(body)
            if not isinstance(data,dict) or set(data)!={"token"}:
                raise ValueError()
            oauth_flow.cancel()
            implicit_flow.cancel()
            callback_flow.cancel()
            yandex.save_token(data["token"])
        except (ValueError,UnicodeError):
            raise HTTPException(422,"yandex_invalid_token") from None
        except yandex.AdapterError as exc:
            raise HTTPException(422 if str(exc)=="yandex_invalid_token" else 503,str(exc)) from None
        return {"configured":yandex.configured()}

    @app.post("/api/v1/yandex/token/remove")
    def yandex_remove(request: Request):
        require(request)
        require_json(request)
        try:
            oauth_flow.cancel()
            implicit_flow.cancel()
            callback_flow.cancel()
            yandex.remove_token()
        except yandex.AdapterError as exc:
            raise HTTPException(503,str(exc)) from None
        return {"configured":False}

    @app.post("/api/v1/yandex/search")
    def search_yandex_catalog(request: Request, q: str=Query(min_length=1,max_length=200),
                              cursor: str=Query("",max_length=4096)):
        require(request)
        require_json(request)
        try:
            return yandex_search.search(q,cursor)
        except yandex.AdapterError as exc:
            code=str(exc)
            raise HTTPException(422 if code=="yandex_invalid_search" else 429 if code=="yandex_rate_limit" else 502,code) from None

    @app.post("/api/v1/yandex/inspect")
    def yandex_inspect(request: Request, body: YandexInspect):
        require(request)
        require_json(request)
        try:
            return yandex.inspect_book(body.source_url)
        except yandex.AdapterError as exc:
            raise HTTPException(422 if str(exc) in ("yandex_invalid_reference","yandex_not_configured") else 502,str(exc)) from None

    @app.get("/api/v1/providers")
    def providers(request: Request):
        require(request)
        return {"direct": {"enabled": True, "formats": list(engine.FORMATS)}, "yandex":{"enabled":yandex.enabled() and yandex.configured(),"configured":yandex.configured(),"formats":["epub","cbz","m4a","mp3","m4b"]}}

    @app.get("/api/v1/downloads/{job_id}/file")
    def result_file(request: Request, job_id: str):
        require(request)
        job = queue.get(db_path, job_id)
        if job["status"] != "completed":
            raise HTTPException(409, "File not ready")
        path=storage.result_file(db_path,job)
        if not path.is_file() or path.is_symlink():
            raise HTTPException(404, "File missing")
        return FileResponse(path, media_type="application/octet-stream", filename=metadata.attachment_name(job))

    @app.post("/api/v1/downloads/{job_id}/metadata/refresh")
    def refresh_metadata(request: Request, job_id: str):
        require(request)
        require_json(request)
        job=queue.get(db_path,job_id)
        if job["status"]!="completed" or job["format"]!="epub":
            raise HTTPException(409,"Completed EPUB required")
        path=storage.result_file(db_path,job)
        if not path.is_file() or path.is_symlink():
            raise HTTPException(404,"File missing")
        data=metadata.read_epub(path)
        if not any(data.values()):
            raise HTTPException(422,"Metadata unavailable")
        return queue.update_metadata(db_path,job_id,data)

    @app.get("/api/v1/downloads/{job_id}/audio-info")
    def audio_info(request: Request, job_id: str):
        require(request)
        from server import audio_assets,prepare_audio
        job=queue.get(db_path,job_id)
        if job["status"]!="completed" or job["format"] not in prepare_audio.FORMATS:
            raise HTTPException(409,"Completed audio required")
        path=storage.result_file(db_path,job)
        if not path.is_file() or path.is_symlink() or path.stat().st_size!=job["size_bytes"]:
            raise HTTPException(404,"File unavailable")
        try:
            return audio_assets.inspect(path,job["format"],audio_limits.load(db_path))
        except Exception:
            raise HTTPException(422,"Audio information unavailable") from None

    @app.get("/api/v1/downloads/{job_id}/cover")
    def result_cover(request: Request, job_id: str):
        require(request)
        job = queue.get(db_path, job_id)
        if job["status"] != "completed" or job["format"] not in ("epub","cbz","m4a","mp3","m4b"):
            raise HTTPException(404, "Cover unavailable")
        path = storage.result_file(db_path,job)
        if not path.is_file() or path.is_symlink():
            raise HTTPException(404, "File missing")
        target = covers.cached(path, db_path.parent / "covers")
        if target is None:
            raise HTTPException(404, "Cover unavailable")
        return FileResponse(target, media_type="image/jpeg")

    @app.post("/api/v1/metadata/refresh-batch")
    def refresh_batch(request: Request, after: str = Query("", max_length=100)):
        require(request)
        require_json(request)
        rows = queue.completed_epubs(db_path, after, 25)
        updated = skipped = 0
        for job in rows:
            try:
                path = storage.result_file(db_path,job)
            except storage.StorageError:
                skipped += 1
                continue
            data = metadata.read_epub(path) if not path.is_symlink() else {}
            if any(data.values()):
                queue.update_metadata(db_path, job["id"], data)
                updated += 1
            else:
                skipped += 1
        return {"updated": updated, "skipped": skipped,
                "next": rows[-1]["id"] if len(rows) == 25 else None}

    @app.get("/api/v1/settings/storage/browse")
    def browse_storage(request: Request, path: str=Query("/",max_length=512), role: str=Query("work",max_length=16)):
        require(request)
        return storage.browse(db_path,path,role)

    @app.post("/api/v1/settings/storage/folder")
    def new_storage_folder(request: Request, body: storage.FolderCreate):
        require(request)
        require_json(request)
        return storage.create_folder(db_path,body)

    @app.get("/api/v1/settings/export/preview")
    def export_preview(request: Request, kind: Literal["epub","audio"], template: str=Query(max_length=512)):
        require(request)
        try:
            return export_naming.preview(template,kind)
        except ValueError:
            raise HTTPException(422,"Invalid export template") from None

    @app.get("/api/v1/settings/storage")
    def get_storage(request: Request):
        require(request)
        return {"settings":storage.load(db_path),"choices":storage.choices(db_path)}

    @app.post("/api/v1/settings/storage")
    def set_storage(request: Request, body: storage.StorageSettings):
        require(request)
        require_json(request)
        saved=storage.save(db_path,body)
        return {"settings":saved,"choices":storage.choices(db_path)}

    @app.get("/api/v1/settings/audio-capacity")
    def get_audio_capacity(request: Request):
        require(request)
        return {"available_cpus":audio_limits.available_cpus()}

    @app.get("/api/v1/settings/audio-limits")
    def get_audio_limits(request: Request):
        require(request)
        return audio_limits.load(db_path)

    @app.post("/api/v1/settings/audio-limits")
    def set_audio_limits(request: Request, body: audio_limits.AudioLimits):
        require(request)
        require_json(request)
        return audio_limits.save(db_path,body)

    @app.get("/api/v1/settings/audio-profiles")
    def audio_profiles(request: Request):
        require(request)
        return profiles.load_audio(db_path)

    @app.post("/api/v1/settings/audio-profiles")
    def set_audio_profiles(request: Request,body: profiles.AudioSettings):
        require(request)
        require_json(request)
        return profiles.save_audio(db_path,body)

    @app.get("/api/v1/profiles")
    def list_profiles(request: Request):
        require(request)
        return profiles.load(db_path)

    @app.post("/api/v1/settings/profiles")
    def set_profiles(request: Request, settings: profiles.Settings):
        require(request)
        require_json(request)
        return profiles.save(db_path, settings)

    @app.get("/api/v1/settings/integration")
    def integration_settings(request: Request):
        require(request)
        return {"key_configured":integration.key_status(db_path),"export_enabled":integration.export_dir(db_path) is not None,"audio_export_enabled":integration.audio_export_dir(db_path) is not None}

    @app.post("/api/v1/settings/integration/key")
    def integration_key(request: Request):
        require(request)
        require_json(request)
        return {"key":integration.rotate_key(db_path)}

    @app.post("/api/v1/settings/integration/revoke")
    def integration_revoke(request: Request):
        require(request)
        require_json(request)
        integration.revoke_key(db_path)
        return {"revoked":True}

    @app.post("/api/v1/exports/{job_id}")
    def export_job(request: Request, job_id: str, repeat: bool=False):
        require(request)
        require_json(request)
        return integration.export_local(db_path,job_id,repeat=repeat)

    @app.get("/api/v1/integration/catalogs")
    def external_catalogs(request: Request):
        integration.require_key(db_path,request.headers.get("authorization"))
        return catalog_list_data(external=True)

    @app.get("/api/v1/integration/catalogs/{catalog_id}/books")
    def external_search(request: Request,catalog_id: str,q: str=Query("",max_length=200),page_token: str | None=Query(None,max_length=12000)):
        integration.require_key(db_path,request.headers.get("authorization"))
        return catalog_books_data(catalog_id,q,page_token,external=True)

    @app.post("/api/v1/integration/jobs",status_code=201)
    def external_create(request: Request,job: NewJob):
        integration.require_key(db_path,request.headers.get("authorization"))
        require_json(request)
        if job.provider!="direct" or job.format!="epub":
            raise HTTPException(422,"Integration supports direct EPUB only")
        return create_job(job,external=True)

    @app.get("/api/v1/integration/jobs/{job_id}")
    def external_status(request: Request,job_id: str):
        integration.require_key(db_path,request.headers.get("authorization"))
        job=integration.own_job(db_path,job_id)
        return {**job,"export":integration.export_status(db_path,job_id)}

    @app.post("/api/v1/integration/jobs/{job_id}/export")
    def external_export(request: Request,job_id: str):
        integration.require_key(db_path,request.headers.get("authorization"))
        require_json(request)
        integration.own_job(db_path,job_id)
        return integration.export(db_path,job_id,integration.export_dir(db_path),legacy_name=True)

    @app.get("/api/v1/settings/catalogs")
    def get_catalog_settings(request: Request):
        require(request)
        return {"items":[opds.public_catalog(c) for c in opds.saved_catalogs(db_path).values()]}

    @app.post("/api/v1/settings/catalogs")
    def set_catalog_settings(request: Request, settings: CatalogSettings):
        require(request)
        require_json(request)
        try:
            return {"items":opds.save_catalogs(db_path,[c.model_dump() for c in settings.items])}
        except engine.ProviderError as exc:
            raise HTTPException(422,str(exc)) from None

    @app.post("/api/v1/settings/catalogs/{catalog_id}/test")
    def test_catalog(request: Request,catalog_id: str):
        require(request)
        require_json(request)
        catalog=opds.saved_catalogs(db_path).get(catalog_id)
        if catalog is None:
            raise HTTPException(404,"Catalog not found")
        try:
            return opds.check_connection(catalog)
        except engine.ProviderError as exc:
            raise HTTPException(502,str(exc)) from None

    @app.get("/api/v1/catalogs")
    def catalog_list(request: Request):
        require(request)
        return catalog_list_data()

    def catalog_list_data(external=False):
        try:
            return {"items":[{"id":c["id"],"name":c["name"],"search":True,"search_mode":"manual" if c["search_template"] else "auto"} for c in opds.saved_catalogs(db_path).values() if not external or not opds.authenticated(c)]}
        except engine.ProviderError as exc:
            raise HTTPException(503, str(exc)) from None

    @app.get("/api/v1/catalogs/{catalog_id}/books")
    def catalog_books(request: Request, catalog_id: str, q: str = Query("", max_length=200), page_token: str | None = Query(None, max_length=12000)):
        require(request)
        return catalog_books_data(catalog_id,q,page_token)

    def catalog_books_data(catalog_id,q,page_token,external=False):
        try:
            catalog = opds.saved_catalogs(db_path).get(catalog_id)
            if catalog is None or (external and opds.authenticated(catalog)):
                raise HTTPException(404, "Catalog not found")
            return opds.browse(catalog,q.strip(),token=page_token)
        except engine.ProviderError as exc:
            raise HTTPException(502,str(exc)) from None

    async def user_body(request):
        data=bytearray()
        async for chunk in request.stream():
            data.extend(chunk)
            if len(data)>8192:
                raise HTTPException(413,"Request too large")
        body=json.loads(data)
        if not isinstance(body,dict):
            raise ValueError("invalid_fields")
        return body

    @app.post("/api/v1/auth/setup",status_code=201)
    async def setup_admin(request: Request):
        require_json(request)
        try:
            body=await user_body(request)
            if set(body)!={"code","password"}:
                raise ValueError("invalid_fields")
            from starlette.concurrency import run_in_threadpool
            await run_in_threadpool(auth.create_admin,db_path,body["code"],body["password"])
        except (ValueError,UnicodeError) as exc:
            detail=str(exc) if str(exc) in ("admin_exists","setup_code_invalid","invalid_password","invalid_fields") else "invalid_fields"
            raise HTTPException(409 if detail=="admin_exists" else 403 if detail=="setup_code_invalid" else 422,detail) from None
        return {"created":True}

    @app.post("/api/v1/auth/admin/password")
    async def change_admin_password(request: Request):
        require_admin(request)
        require_json(request)
        try:
            body=await user_body(request)
            if set(body)!={"current_password","password"}:
                raise ValueError()
        except (ValueError,UnicodeError):
            raise HTTPException(422,"invalid_fields") from None
        from starlette.concurrency import run_in_threadpool
        status=await run_in_threadpool(auth.change_admin_password,db_path,request.cookies.get(COOKIE),body["current_password"],body["password"])
        if status!="ok":
            raise HTTPException({"invalid_password":422,"invalid_current_password":403,"session_expired":401,"rate_limited":429}[status],status)
        oauth_flow.cancel()
        implicit_flow.cancel()
        callback_flow.cancel()
        response=JSONResponse({"ok":True})
        response.delete_cookie(COOKIE,path="/",secure=secure,httponly=True,samesite="strict")
        return response

    @app.get("/api/v1/users")
    def users(request: Request):
        require_admin(request)
        return {"items":auth.user_list(db_path)}

    @app.post("/api/v1/users",status_code=201)
    async def create_user(request: Request):
        require_admin(request)
        require_json(request)
        try:
            body=await user_body(request)
            if set(body)!={"username","password"}:
                raise ValueError("invalid_fields")
            from starlette.concurrency import run_in_threadpool
            return await run_in_threadpool(auth.user_create,db_path,body["username"],body["password"])
        except (ValueError,UnicodeError) as exc:
            detail=str(exc) if str(exc) in ("invalid_username","invalid_password","username_exists","invalid_fields") else "invalid_fields"
            raise HTTPException(409 if detail=="username_exists" else 422,detail) from None

    @app.post("/api/v1/users/{uid}/{action}")
    async def change_user(request: Request,uid: str,action: Literal["password","block","unblock","revoke","delete"]):
        require_admin(request)
        require_json(request)
        try:
            body=await user_body(request)
            expected={"password"} if action=="password" else {"confirm"} if action=="delete" else set()
            if set(body)!=expected or (action=="delete" and body["confirm"] is not True):
                raise ValueError("invalid_fields")
            from starlette.concurrency import run_in_threadpool
            return await run_in_threadpool(auth.user_change,db_path,uid,action,body.get("password"))
        except LookupError:
            raise HTTPException(404,"user_not_found") from None
        except (ValueError,UnicodeError) as exc:
            detail=str(exc) if str(exc) in ("invalid_password","invalid_fields") else "invalid_fields"
            raise HTTPException(422,detail) from None

    @app.get("/users",include_in_schema=False)
    def users_page(request: Request):
        principal=auth.valid(db_path,request.cookies.get(COOKIE))
        if not principal:
            return RedirectResponse("/login",status_code=303)
        if principal["role"]!="admin":
            raise HTTPException(403,"Administrator required")
        return page(USERS_ADMIN)

    @app.get("/login", include_in_schema=False)
    def login_page(request: Request):
        if auth.valid(db_path, request.cookies.get(COOKIE)):
            return RedirectResponse("/", status_code=303)
        if not auth.configured(db_path):
            return page(ADMIN_SETUP)
        return page("""<h2>Вход</h2><form id="login"><label for="user">Логин</label><input id="user" value="admin" autocomplete="username" required maxlength="64"><label for="pw">Пароль</label><div class="login-password"><input id="pw" type="password" autocomplete="current-password" required maxlength="128"><button id="show" type="button" aria-controls="pw" aria-pressed="false">Показать</button></div><button>Войти</button></form><p id="msg" role="status"></p>
<script>
const pw=document.getElementById('pw'),show=document.getElementById('show');show.onclick=()=>{const visible=pw.type==='password';pw.type=visible?'text':'password';show.textContent=visible?'Скрыть':'Показать';show.setAttribute('aria-pressed',String(visible))};
document.getElementById('login').onsubmit=async e=>{e.preventDefault();const msg=document.getElementById('msg');try{const r=await fetch('/api/v1/auth/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({username:document.getElementById('user').value,password:pw.value})});if(r.ok){location.replace('/');return}msg.textContent=r.status===429?'Слишком много попыток. Повторите через минуту.':'Не удалось войти';}catch{msg.textContent='Сервер недоступен';}pw.value='';};
</script>""")

    @app.get("/", include_in_schema=False)
    def home(request: Request):
        if not auth.valid(db_path, request.cookies.get(COOKIE)):
            return RedirectResponse("/login", status_code=303)
        return page(DASHBOARD)

    return app


app = create_app()
