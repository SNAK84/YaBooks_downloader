"""Server foundation with local administrator authentication."""
import os
import sqlite3
from contextlib import asynccontextmanager, closing
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field
from server import auth
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

VERSION = "2.0.0-alpha.2"
SCHEMA_VERSION = 2


def connect(path: Path):
    return sqlite3.connect(path, timeout=5)


def initialize(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(connect(path)) as db, db:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, 1, SCHEMA_VERSION):
            raise RuntimeError("Unsupported database schema")
        db.execute("CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        db.execute("INSERT OR IGNORE INTO metadata VALUES (?, ?)", ("instance_id", str(uuid4())))
        auth.migrate(db)
        db.execute("PRAGMA user_version = 2")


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


def page(body):
    return HTMLResponse("""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>YaBooks Downloader</title>
<style>:root{color-scheme:light dark;font-family:system-ui}body{max-width:720px;margin:48px auto;padding:0 20px}section{border:1px solid #8886;border-radius:12px;padding:24px}label{display:block;margin:12px 0 4px}input,button{font:inherit;padding:9px;border-radius:6px;border:1px solid #888}button{cursor:pointer;margin-top:12px}small{opacity:.7}</style>
</head><body><h1>YaBooks Downloader</h1><small>2.0.0-alpha.2 · AUTH-001</small><section>""" + body + "</section></body></html>")


def create_app(data_dir: Path | None = None, secure_cookie: bool | None = None) -> FastAPI:
    db_path = (data_dir if data_dir is not None else Path(os.environ.get("YABOOKS_DATA_DIR", "/data"))) / "yabooks.sqlite3"
    secure = secure_cookie if secure_cookie is not None else os.environ.get("YABOOKS_SECURE_COOKIE", "0") == "1"

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        initialize(db_path)
        yield

    app = FastAPI(title="YaBooks Downloader", version=VERSION, lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def headers(request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
        return response

    def require(request):
        if not auth.valid(db_path, request.cookies.get(COOKIE)):
            raise HTTPException(401, "Authentication required")

    def require_json(request):
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            raise HTTPException(415, "JSON required")
        if request.headers.get("sec-fetch-site") in ("cross-site", "same-site"):
            raise HTTPException(403, "Cross-origin request rejected")

    @app.get("/api/v1/health")
    def health():
        if not readiness(db_path):
            raise HTTPException(status_code=503, detail="Database unavailable")
        return {"status": "ok", "version": VERSION, "database": "ready"}

    @app.get("/api/v1/info")
    def info(request: Request):
        require(request)
        return {"name": "YaBooks Downloader", "version": VERSION,
                "features": {"downloads": False, "authentication": True, "bookorbit": False}}

    @app.post("/api/v1/auth/login")
    def login(request: Request, credentials: Credentials):
        require_json(request)
        token, status = auth.login(db_path, credentials.username, credentials.password)
        if not token:
            return JSONResponse({"detail": "Too many attempts" if status == 429 else "Invalid credentials"}, status_code=status)
        auth.revoke(db_path, request.cookies.get(COOKIE))
        response = JSONResponse({"username": "admin"})
        response.set_cookie(COOKIE, token, max_age=auth.SESSION_SECONDS, httponly=True,
                            secure=secure, samesite="strict", path="/")
        return response

    @app.get("/api/v1/auth/me")
    def me(request: Request):
        require(request)
        return {"username": "admin"}

    @app.post("/api/v1/auth/logout")
    def logout(request: Request):
        require_json(request)
        auth.revoke(db_path, request.cookies.get(COOKIE))
        response = JSONResponse({"status": "ok"})
        response.delete_cookie(COOKIE, path="/", secure=secure, httponly=True, samesite="strict")
        return response

    @app.get("/login", include_in_schema=False)
    def login_page(request: Request):
        if auth.valid(db_path, request.cookies.get(COOKIE)):
            return RedirectResponse("/", status_code=303)
        if not auth.configured(db_path):
            return page("<h2>Первичная настройка</h2><p>Администратор ещё не создан. Выполните в терминале сервера:</p><pre>docker compose exec yabooks python -m server.admin set-password</pre><a href='/login'>Обновить</a>")
        return page("""<h2>Вход</h2><form id="login"><label for="user">Логин</label><input id="user" value="admin" autocomplete="username" required maxlength="64"><label for="pw">Пароль</label><input id="pw" type="password" autocomplete="current-password" required maxlength="128"><div><label><input type="checkbox" id="show"> Показать пароль</label></div><button>Войти</button></form><p id="msg" role="status"></p>
<script>
const pw=document.getElementById('pw');document.getElementById('show').onchange=e=>pw.type=e.target.checked?'text':'password';
document.getElementById('login').onsubmit=async e=>{e.preventDefault();const msg=document.getElementById('msg');try{const r=await fetch('/api/v1/auth/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({username:document.getElementById('user').value,password:pw.value})});if(r.ok){location.replace('/');return}msg.textContent=r.status===429?'Слишком много попыток. Повторите через минуту.':'Не удалось войти';}catch{msg.textContent='Сервер недоступен';}pw.value='';};
</script>""")

    @app.get("/", include_in_schema=False)
    def home(request: Request):
        if not auth.valid(db_path, request.cookies.get(COOKIE)):
            return RedirectResponse("/login", status_code=303)
        return page("""<h2>Панель управления</h2><p>Пользователь: admin</p><p>Загрузки и BookOrbit пока недоступны.</p><p><a href="/api/v1/health">Состояние API</a> · <a href="/api/v1/info">Информация</a></p><button id="logout">Выйти</button><p id="msg" role="status"></p>
<script>document.getElementById('logout').onclick=async()=>{try{const r=await fetch('/api/v1/auth/logout',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});if(r.ok){location.replace('/login');return}}catch{}document.getElementById('msg').textContent='Не удалось выйти';};</script>""")

    return app


app = create_app()
