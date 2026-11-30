"""Read-only server foundation; no source credentials or download jobs yet."""
import os
import sqlite3
from contextlib import asynccontextmanager, closing
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse

VERSION = "2.0.0-alpha.1"
SCHEMA_VERSION = 1


def connect(path: Path):
    return sqlite3.connect(path, timeout=5)


def initialize(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(connect(path)) as db, db:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, SCHEMA_VERSION):
            raise RuntimeError("Unsupported database schema")
        db.execute("CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        db.execute("INSERT OR IGNORE INTO metadata VALUES (?, ?)", ("instance_id", str(uuid4())))
        db.execute("PRAGMA user_version = 1")


def readiness(path: Path) -> bool:
    # mode=ro avoids creating a new empty database during a health check.
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            instance = db.execute("SELECT value FROM metadata WHERE key = 'instance_id'").fetchone()
            return version == SCHEMA_VERSION and bool(instance and instance[0])
    except (sqlite3.Error, OSError):
        return False


def create_app(data_dir: Path | None = None) -> FastAPI:
    db_path = (data_dir if data_dir is not None else Path(os.environ.get("YABOOKS_DATA_DIR", "/data"))) / "yabooks.sqlite3"

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        initialize(db_path)
        yield

    app = FastAPI(title="YaBooks Downloader", version=VERSION, lifespan=lifespan)

    @app.get("/api/v1/health")
    def health():
        if not readiness(db_path):
            raise HTTPException(status_code=503, detail="Database unavailable")
        return {"status": "ok", "version": VERSION, "database": "ready"}

    @app.get("/api/v1/info")
    def info():
        return {"name": "YaBooks Downloader", "version": VERSION,
                "features": {"downloads": False, "authentication": False, "bookorbit": False}}

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    def home():
        return """<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>YaBooks Downloader</title><style>
:root{color-scheme:light dark;font-family:system-ui,sans-serif}body{max-width:760px;margin:48px auto;padding:0 20px}
section{border:1px solid #8886;border-radius:12px;padding:20px;margin:24px 0}a{color:inherit}small{opacity:.7}
</style></head><body><h1>YaBooks Downloader</h1><small>2.0.0-alpha.1 · CORE-001</small>
<section><h2>Состояние сервера</h2><p id="status" role="status">Проверка…</p>
<p>Серверный каркас. Загрузки, авторизация и интеграция BookOrbit пока недоступны.</p>
<p><a href="/docs">Документация API</a> · <a href="/api/v1/health">Health API</a></p></section>
<script>fetch('/api/v1/health',{cache:'no-store'}).then(r=>{if(!r.ok)throw Error();return r.json()})
.then(d=>{document.getElementById('status').textContent=d.status==='ok'?'Сервер и база данных готовы':'Ошибка сервера'})
.catch(()=>{document.getElementById('status').textContent='Сервер или база данных недоступны'});</script></body></html>"""

    return app


app = create_app()
