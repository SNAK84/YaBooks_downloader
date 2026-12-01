import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from fastapi.testclient import TestClient
from server.app import VERSION, create_app, COOKIE
from server.auth import set_password, digest

PASSWORD = "Test-password-123!"


class ServerTests(unittest.TestCase):
    def setUp(self):
        # API tests control queue state explicitly; never run real network jobs in the background.
        from unittest.mock import patch
        worker = patch("server.engine.Worker.loop", return_value=None)
        worker.start()
        self.addCleanup(worker.stop)

    def test_shared_workspace_and_admin_account_management(self):
        from unittest.mock import patch
        from server import auth, yandex
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            db=root/"yabooks.sqlite3"
            app=create_app(root)
            with TestClient(app) as admin:
                set_password(db,PASSWORD)
                self.assertEqual(admin.post("/api/v1/auth/login",json={"username":"admin","password":PASSWORD}).status_code,200)
                user_data=admin.post("/api/v1/users",json={"username":"alice","password":PASSWORD})
                self.assertEqual(user_data.status_code,201,user_data.text)
                alice=user_data.json()
                uid=alice["id"]
                self.assertNotIn("verifier",str(admin.get("/api/v1/users").json()))
                self.assertEqual(admin.post("/api/v1/users",json={"username":"ALICE","password":PASSWORD}).status_code,409)
                self.assertEqual(admin.post("/api/v1/users",json={"username":"admin","password":PASSWORD}).status_code,422)
                payload={"source_url":"https://example.org/shared.epub","format":"epub","provider":"direct","title":"Shared"}
                job=admin.post("/api/v1/downloads",json=payload).json()
                # Separate HTTP cookies, same running application lifespan.
                with closing(TestClient(app)) as user:
                    self.assertEqual(user.post("/api/v1/auth/login",json={"username":"alice","password":PASSWORD}).status_code,200)
                    self.assertEqual(user.get("/api/v1/auth/me").json()["role"],"user")
                    self.assertIn('id="pagetitle">Добавить книги',user.get("/").text)
                    self.assertEqual(user.get("/api/v1/users").status_code,403)
                    self.assertEqual(user.post("/api/v1/users",json={"username":"bob","password":PASSWORD}).status_code,403)
                    self.assertEqual(user.get("/users").status_code,403)
                    self.assertEqual(user.post("/api/v1/users/"+uid+"/block",json={}).status_code,403)
                    for path in ("/api/v1/settings/storage","/api/v1/settings/catalogs","/api/v1/yandex/status","/api/v1/settings/integration"):
                        self.assertEqual(user.get(path).status_code,200)
                    self.assertEqual(user.get("/api/v1/downloads").json()["items"][0]["id"],job["id"])
                    self.assertEqual(user.post("/api/v1/downloads",json=payload).status_code,409)
                    self.assertEqual(user.post("/api/v1/downloads/"+job["id"]+"/pause",json={}).status_code,200)
                    self.assertEqual(admin.get("/api/v1/downloads/"+job["id"]).json()["status"],"paused")
                    other=user.post("/api/v1/downloads",json={**payload,"source_url":"https://example.org/second.epub"}).json()
                    self.assertEqual(admin.get("/api/v1/downloads/"+other["id"]).status_code,200)
                    self.assertEqual(admin.post("/api/v1/users/"+uid+"/block",json={}).status_code,200)
                    self.assertEqual(user.get("/api/v1/downloads").status_code,401)
                    self.assertEqual(admin.get("/api/v1/downloads").json()["total"],2)
                    self.assertEqual(admin.post("/api/v1/users/"+uid+"/unblock",json={}).status_code,200)
                    self.assertEqual(user.post("/api/v1/auth/login",json={"username":"alice","password":PASSWORD}).status_code,200)
                    self.assertEqual(admin.post("/api/v1/users/"+uid+"/password",json={"password":PASSWORD+"new"}).status_code,200)
                    self.assertEqual(user.get("/api/v1/auth/me").status_code,401)
                    self.assertEqual(user.post("/api/v1/auth/login",json={"username":"alice","password":PASSWORD+"new"}).status_code,200)
                    self.assertEqual(admin.post("/api/v1/users/"+uid+"/revoke",json={}).status_code,200)
                    self.assertEqual(user.get("/api/v1/auth/me").status_code,401)
                    self.assertEqual(user.post("/api/v1/auth/login",json={"username":"alice","password":PASSWORD+"new"}).status_code,200)
                    self.assertEqual(admin.post("/api/v1/users/"+uid+"/delete",json={"confirm":True}).status_code,200)
                    self.assertEqual(user.get("/api/v1/auth/me").status_code,401)
                    self.assertEqual(admin.get("/api/v1/downloads").json()["total"],2)
                    self.assertEqual(admin.get("/api/v1/auth/me").json()["role"],"admin")

    def test_new_password_policy_and_legacy_login(self):
        from server import auth
        from contextlib import closing
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            db=root/"yabooks.sqlite3"
            with TestClient(create_app(root)) as client:
                # A password accepted by previous versions but lacking the new classes.
                old="oldpasswordonly"
                salt="ab"*16
                with closing(sqlite3.connect(db)) as conn,conn:
                    conn.execute("INSERT INTO admin VALUES (1,?,?)",(salt,auth.derive(old,salt)))
                self.assertEqual(client.post("/api/v1/auth/login",json={"username":"admin","password":old}).status_code,200)
                token=client.cookies.get(COOKIE)
                html=client.get("/users").text
                for expected in ('class="workspace"','aria-label="Разделы"','href="/#downloads"','id="userslink" href="/users" aria-current="page"','class="userspage"','passwordChecks','passwordrules','aria-pressed'):
                    self.assertIn(expected,html)
                for bad in ("A1!bc","test1!","TEST1!","Test!!","Test12","Test1@".replace("@","?"),"A1!"+"x"*126):
                    self.assertFalse(auth.valid_new_password(bad))
                    with self.assertRaises(ValueError):
                        auth.set_password(db,bad)
                    r=client.post("/api/v1/users",json={"username":"reader","password":bad})
                    self.assertEqual(r.status_code,422)
                    self.assertEqual(r.json()["detail"],"invalid_password")
                for symbol in "!@#$%^&*-_":
                    self.assertTrue(auth.valid_new_password("Test1"+symbol))
                self.assertTrue(auth.valid_new_password("A1!"+"x"*125))
                self.assertEqual(client.cookies.get(COOKIE),token)
                self.assertEqual(client.get("/api/v1/auth/me").status_code,200)
                created=client.post("/api/v1/users",json={"username":"reader","password":"Test1!"})
                self.assertEqual(created.status_code,201,created.text)
                uid=created.json()["id"]
                self.assertEqual(client.post("/api/v1/users/"+uid+"/password",json={"password":"test12"}).status_code,422)
                self.assertEqual(client.post("/api/v1/users/"+uid+"/password",json={"password":"New1!x"}).status_code,200)
                auth.set_password(db,"Test1!")
                self.assertEqual(client.get("/api/v1/auth/me").status_code,401)
                self.assertEqual(client.post("/api/v1/auth/login",json={"username":"admin","password":"Test1!"}).status_code,200)
                self.assertEqual(client.post("/api/v1/auth/login",json={"username":"reader","password":"New1!x"}).status_code,200)
                self.assertEqual(client.get("/users").status_code,403)

    def test_browser_admin_setup_and_password_change(self):
        from server import auth
        from contextlib import closing
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            db=root/"yabooks.sqlite3"
            app=create_app(root)
            with TestClient(app) as client:
                self.assertIn("Первичная настройка",client.get("/login").text)
                self.assertIn("setup-code",client.get("/login").text)
                setup="/api/v1/auth/setup"
                change="/api/v1/auth/admin/password"
                self.assertEqual(client.post(setup,json={"code":"x"*43,"password":"Test1!"}).status_code,403)
                with patch.object(auth.time,"time",return_value=1000):
                    expired=auth.issue_setup_code(db)
                self.assertEqual(client.post(setup,json={"code":expired,"password":"Test1!"}).status_code,403)
                old=auth.issue_setup_code(db)
                code=auth.issue_setup_code(db)
                self.assertNotEqual(old,code)
                with closing(sqlite3.connect(db)) as conn:
                    value=conn.execute("SELECT value FROM metadata WHERE key=?",(auth.SETUP_KEY,)).fetchone()[0]
                    self.assertNotIn(code,value)
                    self.assertTrue(value.endswith(auth.digest(code)))
                self.assertEqual(client.post(setup,json={"code":old,"password":"Test1!"}).status_code,403)
                self.assertEqual(client.post(setup,json={"code":code,"password":"bad"}).status_code,422)
                self.assertEqual(client.post(setup,json={"code":code,"password":"Test1!"},headers={"sec-fetch-site":"cross-site"}).status_code,403)
                self.assertEqual(client.post(setup,json={"code":code,"password":"Test1!"}).status_code,201)
                self.assertEqual(client.post(setup,json={"code":code,"password":"New1!x"}).status_code,409)
                with self.assertRaises(ValueError):
                    auth.issue_setup_code(db)
                self.assertEqual(client.post(change,json={"current_password":"Test1!","password":"New1!x"}).status_code,401)
                self.assertEqual(client.post("/api/v1/auth/login",json={"username":"admin","password":"Test1!"}).status_code,200)
                self.assertIn("Сменить пароль администратора",client.get("/users").text)
                self.assertEqual(client.post("/api/v1/users",json={"username":"reader","password":"Test1!"}).status_code,201)
                # Separate HTTP cookies, same running application lifespan.
                with closing(TestClient(app)) as user:
                    self.assertEqual(user.post("/api/v1/auth/login",json={"username":"reader","password":"Test1!"}).status_code,200)
                    self.assertEqual(user.post(change,json={"current_password":"Test1!","password":"New1!x"}).status_code,403)
                    self.assertEqual(client.post(change,json={"current_password":"wrong","password":"New1!x"}).status_code,403)
                    self.assertEqual(client.post(change,json={"current_password":"Test1!","password":"bad"}).status_code,422)
                    self.assertEqual(client.post(change,json={"current_password":"Test1!","password":"New1!x"},headers={"sec-fetch-site":"cross-site"}).status_code,403)
                    old_session=client.cookies.get(COOKIE)
                    self.assertEqual(client.post(change,json={"current_password":"Test1!","password":"New1!x"}).status_code,200)
                    self.assertEqual(client.get("/api/v1/auth/me",cookies={COOKIE:old_session}).status_code,401)
                    self.assertEqual(user.get("/api/v1/auth/me").status_code,200)
                    self.assertEqual(client.post("/api/v1/auth/login",json={"username":"admin","password":"New1!x"}).status_code,200)

    def test_bookfetch_brand_preserves_service_contract(self):
        from server import brand
        from server.app import SCHEMA_VERSION
        from server.layout import workspace_start
        self.assertEqual(COOKIE,"yabooks_session")
        self.assertEqual(SCHEMA_VERSION,14)
        from xml.etree import ElementTree as ET
        for data in (brand.ICON,*brand.LOGOS.values()):
            node=ET.fromstring(data)
            self.assertTrue(node.tag.endswith("svg"))
            self.assertIn('id="bookfetch-mark"',data)
            self.assertNotIn("<script",data)
            self.assertNotIn("<image",data)
        for active in (None,"users"):
            html=workspace_start(active)
            self.assertIn('src="/favicon.svg"',html)
            self.assertIn(brand.SHORT_NAME,html)
            self.assertIn(brand.PUBLISHER,html)
            self.assertIn('id="logout"',html)
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            with TestClient(create_app(root)) as client:
                self.assertIn("<title>Nyxor BookFetch</title>",client.get("/login").text)
                icon=client.get("/favicon.svg")
                self.assertEqual(icon.status_code,200)
                self.assertIn("image/svg+xml",icon.headers["content-type"])
                self.assertEqual(icon.text,brand.ICON)
                for theme in ("light","dark"):
                    response=client.get("/brand/logo-"+theme+".svg")
                    self.assertEqual(response.status_code,200)
                    self.assertIn("image/svg+xml",response.headers["content-type"])
                    self.assertEqual(response.text,brand.LOGOS[theme])
                self.assertIn('class="loginbrand"',client.get("/login").text)
                set_password(root/"yabooks.sqlite3",PASSWORD)
                client.post("/api/v1/auth/login",json={"username":"admin","password":PASSWORD})
                self.assertEqual(client.get("/api/v1/info").json()["name"],brand.NAME)
                self.assertEqual(client.get("/api/v1/health").json()["version"],VERSION)

    def test_brand_theme_contrast(self):
        import re
        from server.layout import UI_CSS
        tokens=dict((name,(light,dark)) for name,light,dark in re.findall(r"--app-([a-z-]+):light-dark\((#[0-9a-f]{6}),(#[0-9a-f]{6})\)",UI_CSS))
        def lum(color):
            channels=[int(color[i:i+2],16)/255 for i in (1,3,5)]
            return sum(w*(v/12.92 if v<=.04045 else ((v+.055)/1.055)**2.4) for w,v in zip((.2126,.7152,.0722),channels))
        for mode in (0,1):
            for fg,bg in (("text","bg"),("text","panel"),("muted","panel"),("placeholder","field"),("accent","panel"),("onaccent","accent"),("onaccent","accent-hover")):
                a,b=sorted((lum(tokens[fg][mode]),lum(tokens[bg][mode])))
                self.assertGreaterEqual((b+.05)/(a+.05),4.5,(fg,bg,mode))

    def test_auth_and_logout(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            with TestClient(create_app(path)) as client:
                self.assertEqual(client.get("/api/v1/health").json(), {"status": "ok", "version": VERSION, "database": "ready"})
                self.assertEqual(client.get("/api/v1/info").status_code, 401)
                self.assertIn("Первичная настройка", client.get("/").text)
                set_password(path / "yabooks.sqlite3", PASSWORD)
                self.assertEqual(client.post("/api/v1/auth/login", json={"username":"admin","password":"wrong"}).status_code, 401)
                response = client.post("/api/v1/auth/login", json={"username":"admin","password":PASSWORD})
                self.assertEqual(response.status_code, 200)
                self.assertIn("HttpOnly", response.headers["set-cookie"])
                token = client.cookies.get(COOKIE)
                with sqlite3.connect(path / "yabooks.sqlite3") as db:
                    self.assertEqual(db.execute("SELECT digest FROM sessions").fetchone()[0], digest(token))
                    self.assertNotIn(PASSWORD, str(db.execute("SELECT * FROM admin").fetchone()))
                self.assertTrue(client.get("/api/v1/info").json()["features"]["authentication"])
                self.assertIn('id="pagetitle">Добавить книги', client.get("/").text)
                self.assertEqual(client.post("/api/v1/auth/logout", data={}).status_code, 415)
                self.assertEqual(client.post("/api/v1/auth/logout", json={}, headers={"sec-fetch-site":"cross-site"}).status_code, 403)
                self.assertEqual(client.post("/api/v1/auth/logout", json={}).status_code, 200)
                self.assertEqual(client.get("/api/v1/auth/me", cookies={COOKIE:token}).status_code, 401)

    def test_queue_database_lock_is_retryable_and_preserves_session(self):
        from contextlib import closing
        from unittest.mock import patch
        from server import auth
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)
            db_path=path/"yabooks.sqlite3"
            with TestClient(create_app(path)) as client:
                set_password(db_path,PASSWORD)
                self.assertEqual(client.post("/api/v1/auth/login",json={"username":"admin","password":PASSWORD}).status_code,200)
                token=client.cookies.get(COOKIE)
                with closing(sqlite3.connect(db_path,timeout=0.1)) as writer:
                    writer.execute("BEGIN EXCLUSIVE")
                    try:
                        with patch.object(auth,"connect",side_effect=lambda p:sqlite3.connect(p,timeout=0.02)):
                            response=client.get("/api/v1/downloads")
                            self.assertEqual(response.status_code,503)
                            self.assertEqual(response.json(),{"detail":"database_busy"})
                            self.assertEqual(response.headers["retry-after"],"3")
                            self.assertEqual(client.cookies.get(COOKIE),token)
                    finally:
                        writer.rollback()
                self.assertEqual(client.get("/api/v1/downloads").status_code,200)
                self.assertEqual(client.get("/api/v1/auth/me").status_code,200)
                with patch.object(auth,"valid",side_effect=sqlite3.OperationalError("no such table: sessions")):
                    response=client.get("/api/v1/downloads")
                    self.assertEqual(response.status_code,500)
                    self.assertEqual(response.json(),{"detail":"database_error"})
                self.assertEqual(client.get("/api/v1/auth/me",cookies={COOKIE:"x"*43}).status_code,401)

    def test_migration_and_session_restart_reset(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            with sqlite3.connect(path / "yabooks.sqlite3") as db:
                db.execute("CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
                db.execute("INSERT INTO metadata VALUES ('instance_id','original')")
                db.execute("PRAGMA user_version=1")
            with TestClient(create_app(path)) as client:
                set_password(path / "yabooks.sqlite3", PASSWORD)
                client.post("/api/v1/auth/login", json={"username":"admin","password":PASSWORD})
                token = client.cookies.get(COOKIE)
            with TestClient(create_app(path)) as client:
                client.cookies.set(COOKIE, token)
                self.assertEqual(client.get("/api/v1/auth/me").status_code, 200)
                with sqlite3.connect(path / "yabooks.sqlite3") as db:
                    self.assertEqual(db.execute("SELECT value FROM metadata WHERE key='instance_id'").fetchone()[0], "original")
                set_password(path / "yabooks.sqlite3", PASSWORD+"2")
                self.assertEqual(client.get("/api/v1/auth/me").status_code, 401)

    def test_rate_limit_and_secure_cookie(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)
            with TestClient(create_app(path, secure_cookie=True), base_url="https://testserver") as client:
                set_password(path / "yabooks.sqlite3", PASSWORD)
                for _ in range(5):
                    self.assertEqual(client.post("/api/v1/auth/login", json={"username":"admin","password":"bad"}).status_code,401)
                self.assertEqual(client.post("/api/v1/auth/login", json={"username":"admin","password":PASSWORD}).status_code,429)
                set_password(path / "yabooks.sqlite3", PASSWORD)
                response=client.post("/api/v1/auth/login", json={"username":"admin","password":PASSWORD})
                self.assertIn("Secure", response.headers["set-cookie"])
                self.assertEqual(client.get("/api/v1/auth/me").status_code,200)

    def test_missing_database_is_unhealthy(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)
            with TestClient(create_app(path)) as client:
                (path / "yabooks.sqlite3").unlink()
                self.assertEqual(client.get("/api/v1/health").status_code,503)
                self.assertFalse((path / "yabooks.sqlite3").exists())

    def test_unsupported_schema_fails_startup(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)
            with sqlite3.connect(path / "yabooks.sqlite3") as db:
                db.execute("PRAGMA user_version=99")
            with self.assertRaises(RuntimeError):
                with TestClient(create_app(path)):
                    pass

    def test_queue_lifecycle_and_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)
            payload={"source_url":"https://example.org/book/123","title":"Example","format":"m4a"}
            with TestClient(create_app(path)) as client:
                self.assertEqual(client.get("/api/v1/downloads").status_code,401)
                self.assertEqual(client.post("/api/v1/downloads",json=payload).status_code,401)
                set_password(path / "yabooks.sqlite3", PASSWORD)
                client.post("/api/v1/auth/login",json={"username":"admin","password":PASSWORD})
                token=client.cookies.get(COOKIE)
                self.assertEqual(client.post("/api/v1/downloads",json=payload,headers={"sec-fetch-site":"cross-site"}).status_code,403)
                response=client.post("/api/v1/downloads",json=payload)
                self.assertEqual(response.status_code,201)
                job=response.json()
                self.assertEqual(job["status"],"queued")
                self.assertEqual(client.post("/api/v1/downloads",json=payload).status_code,409)
                self.assertEqual(client.post("/api/v1/downloads",json={**payload,"source_url":"https://example.org/book?token=secret"}).status_code,422)
                self.assertEqual(client.post("/api/v1/downloads",json={**payload,"source_url":"file:///etc/passwd"}).status_code,422)
                url="/api/v1/downloads/"+job["id"]
                self.assertEqual(client.post(url+"/pause",json={}).json()["status"],"paused")
                self.assertEqual(client.get("/api/v1/downloads?status=paused").json()["total"],1)
            with TestClient(create_app(path)) as client:
                client.cookies.set(COOKIE,token)
                self.assertEqual(client.get(url).json()["status"],"paused")
                self.assertEqual(client.post(url+"/resume",json={}).json()["status"],"queued")
                self.assertEqual(client.post(url+"/cancel",json={}).json()["status"],"canceled")
                self.assertEqual(client.post(url+"/resume",json={}).status_code,409)
                self.assertEqual(client.post("/api/v1/downloads",json=payload).status_code,201)
                self.assertEqual(client.get("/api/v1/downloads?limit=1").json()["total"],2)
                self.assertIn("Тестовая очередь",client.get("/").text)


    def test_direct_enabled_and_pending_not_claimed(self):
        from server import queue
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)
            with TestClient(create_app(path)) as client:
                set_password(path / "yabooks.sqlite3", PASSWORD)
                client.post("/api/v1/auth/login",json={"username":"admin","password":PASSWORD})
                payload={"source_url":"https://example.org/a.epub","format":"epub","provider":"direct"}
                self.assertTrue(client.get("/api/v1/providers").json()["direct"]["enabled"])
                self.assertEqual(client.post("/api/v1/downloads",json=payload).status_code,201)
                self.assertEqual(client.post("/api/v1/downloads",json={**payload,"provider":"pending"}).status_code,409)
                self.assertEqual(client.post("/api/v1/downloads",json={**payload,"source_url":"https://example.org/pending.epub","provider":"pending"}).status_code,201)
                self.assertIsNotNone(queue.claim(path / "yabooks.sqlite3",("direct",)))
                self.assertIsNone(queue.claim(path / "yabooks.sqlite3",("direct",)))

    def test_single_application_instance_and_lock_release(self):
        from server import engine,queue
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            with TestClient(create_app(root)) as first:
                db=root/"yabooks.sqlite3"
                job=queue.create(db,"https://example.org/a.epub","test","epub")
                queue.claim(db,("pending",))
                self.assertEqual(queue.get(db,job["id"])["status"],"running")
                with self.assertRaisesRegex(RuntimeError,"Another YaBooks instance"):
                    with TestClient(create_app(root)):
                        pass
                self.assertEqual(queue.get(db,job["id"])["status"],"running")
                self.assertEqual(first.get("/api/v1/health").status_code,200)
            with TestClient(create_app(root)) as restarted:
                self.assertEqual(restarted.get("/api/v1/health").status_code,200)
                self.assertEqual(queue.get(db,job["id"])["status"],"queued")
            self.assertTrue((root/".yabooks-instance.lock").is_file())

    def test_validation_never_echoes_credentials(self):
        from server import auth
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            with TestClient(create_app(root)) as client:
                db=root/"yabooks.sqlite3"
                set_password(db,PASSWORD)
                secret="SENSITIVE-DO-NOT-ECHO-"*20
                r=client.post("/api/v1/auth/login",json={"username":"admin","password":secret})
                self.assertEqual(r.status_code,422)
                self.assertEqual(r.json(),{"detail":"invalid_request"})
                self.assertNotIn(secret,r.text)
                r=client.post("/api/v1/auth/login",content=b'{"username":"admin","password":"\ud800"}',headers={"Content-Type":"application/json"})
                self.assertEqual(r.status_code,422)
                self.assertEqual(auth.login(db,"admin","\ud800"),(None,401))
                self.assertEqual(client.post("/api/v1/auth/login",json={"username":"admin","password":PASSWORD}).status_code,200)
                r=client.post("/api/v1/settings/catalogs",json={"items":[{"id":"test","name":"Test","url":"https://example.org/","auth_type":"bearer","auth_secret":secret*10}]})
                self.assertEqual(r.status_code,422)
                self.assertEqual(r.json(),{"detail":"invalid_request"})
                self.assertNotIn(secret,r.text)

    def test_archive_rejects_protection_aliases_and_unsafe_entries(self):
        import stat
        import zipfile
        from server import engine
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"unsafe.epub"
            for name in ("META-INF/Encryption.XML","meta-inf/RIGHTS.xml","META-INF/license.lcpl"):
                with zipfile.ZipFile(path,"w") as z:
                    z.writestr("mimetype","application/epub+zip")
                    z.writestr("META-INF/container.xml","<container/>")
                    z.writestr(name,"<protected/>")
                with self.assertRaisesRegex(engine.ProviderError,"encrypted_epub_unsupported"):
                    engine.validate(path,"epub",lambda:None)
            for name in ("folder/./page.jpg","folder//page.jpg","../page.jpg"):
                with zipfile.ZipFile(path,"w") as z:
                    z.writestr(name,b"test")
                with self.assertRaisesRegex(engine.ProviderError,"unsafe_archive"):
                    engine.validate(path,"cbz",lambda:None)
            with zipfile.ZipFile(path,"w") as z:
                info=zipfile.ZipInfo("page.jpg")
                info.create_system=3
                info.external_attr=(stat.S_IFLNK|0o777)<<16
                z.writestr(info,"/etc/passwd")
            with self.assertRaisesRegex(engine.ProviderError,"unsafe_archive"):
                engine.validate(path,"cbz",lambda:None)

    def test_reader_links_and_invalid_batch_do_not_create_partial_jobs(self):
        from server import queue,yandex
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            with TestClient(create_app(root)) as client:
                db=root/"yabooks.sqlite3"
                set_password(db,PASSWORD)
                client.post("/api/v1/auth/login",json={"username":"admin","password":PASSWORD})
                data={"source_url":"https://books.yandex.ru/reader/sample123?resource=serial&episode=1","format":"epub","provider":"yandex","export_authorized":True}
                with patch.object(yandex,"configured",return_value=True),patch.object(yandex,"enabled",return_value=True),patch.object(queue,"claim",return_value=None):
                    r=client.post("/api/v1/yandex/batch",json=[data,{**data,"profile_id":"invalid"}])
                    self.assertEqual(r.status_code,422)
                    self.assertEqual(queue.list_jobs(db,None,25,0)["total"],0)
                    r=client.post("/api/v1/downloads",json=data)
                    self.assertEqual(r.status_code,201)
                    self.assertEqual(r.json()["source_url"],"https://books.yandex.ru/serials/sample123")
                    self.assertEqual(client.post("/api/v1/downloads",json={**data,"provider":"direct"}).status_code,422)

    def test_direct_worker_and_validation(self):
        import zipfile
        from server import engine, queue
        from server.app import initialize
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"yabooks.sqlite3"
            initialize(path)
            def fake(url,target,check):
                check()
                with zipfile.ZipFile(target,"w") as z:
                    z.writestr("mimetype","application/epub+zip")
                    z.writestr("META-INF/container.xml","<container/>")
                return target.stat().st_size
            worker=engine.Worker(path,fake)
            worker.results.mkdir()
            job=queue.create(path,"https://example.org/a.epub","","epub","direct")
            self.assertTrue(worker.run_once())
            self.assertEqual(queue.get(path,job["id"])["status"],"completed")
            self.assertTrue((worker.results/(job["id"]+".epub")).is_file())
            bad=queue.create(path,"https://127.0.0.1/a.epub","","epub","direct")
            self.assertTrue(worker.run_once())
            self.assertEqual(queue.get(path,bad["id"])["status"],"failed")
            with self.assertRaises(engine.ProviderError):
                engine.public_addresses("127.0.0.1")
            badzip=worker.results/"bad.zip"
            with zipfile.ZipFile(badzip,"w") as z:
                z.writestr("../escape.jpg",b"bad")
            with self.assertRaises(engine.ProviderError):
                engine.validate(badzip,"cbz",lambda:None)

    def test_migrate_queue_v3(self):
        from server.app import initialize
        from server import queue
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"yabooks.sqlite3"
            with sqlite3.connect(p) as db:
                db.execute("CREATE TABLE jobs(id TEXT PRIMARY KEY,source_url TEXT,title TEXT,format TEXT,status TEXT,created_at INTEGER,updated_at INTEGER)")
                db.execute("INSERT INTO jobs VALUES ('old','https://example.org/a','Title','epub','paused',1,1)")
                db.execute("PRAGMA user_version=3")
            initialize(p)
            self.assertEqual(queue.get(p,"old")["provider"],"pending")
            self.assertEqual(queue.get(p,"old")["status"],"paused")


    def test_direct_query_validation_and_forwarding(self):
        from server import engine
        from unittest.mock import patch, MagicMock
        from server.app import NewJob
        base = "https://example.org/download"
        query = "?out=epub&md5=" + "a"*32
        with patch.dict("os.environ", {}, clear=False):
            self.assertEqual(NewJob(source_url=base+query,format="epub",provider="direct").source_url,base+query)
            for suffix in ("?token=secret", query+"&token=secret", query+"&out=epub", "?out=epub&md5=x", "?out=mp3&md5="+"a"*32):
                with self.assertRaises(engine.ProviderError):
                    engine.check_reference(base+suffix)
            self.assertEqual(engine.check_reference("https://other.example/book.epub").hostname,"other.example")
            for url in ("https://127.0.0.1/book", "https://192.168.1.1/book", "https://[::1]/book", "https://169.254.169.254/book"):
                with self.assertRaises(engine.ProviderError):
                    engine.check_reference(url)
            with patch.object(engine.socket,"getaddrinfo",return_value=[(2,1,6,"",("192.168.1.1",443))]):
                with self.assertRaisesRegex(engine.ProviderError,"non_public_address"):
                    engine.public_addresses("public-looking.example")
            with tempfile.TemporaryDirectory() as tmp:
                with patch.object(engine,"PinnedHTTPS") as conn:
                    response=conn.return_value.getresponse.return_value.__enter__.return_value
                    response.status=200
                    response.getheader.side_effect=lambda key, default=None: {"Content-Length":"3"}.get(key,default)
                    response.read1.side_effect=[b"abc",b""]
                    target=Path(tmp)/"sample"
                    self.assertEqual(engine.fetch(base+query,target,lambda:None),3)
                    self.assertEqual(conn.return_value.request.call_args.args[:2],("GET","/download"+query))
                with TestClient(create_app(Path(tmp))) as client:
                    set_password(Path(tmp)/"yabooks.sqlite3",PASSWORD)
                    client.post("/api/v1/auth/login",json={"username":"admin","password":PASSWORD})
                    self.assertEqual(client.post("/api/v1/downloads",json={"source_url":base+query,"format":"epub","provider":"pending"}).status_code,422)


    def test_direct_timeout_diagnostics(self):
        from server import engine
        from unittest.mock import patch
        import socket
        import ssl
        import http.client
        with tempfile.TemporaryDirectory() as tmp:
            target=Path(tmp)/"sample"
            url="https://example.org/sample.epub"
            for stage, error, expected in (
                ("request", TimeoutError(), "connect_timeout"),
                ("getresponse", TimeoutError(), "response_timeout"),
                ("getresponse", ssl.SSLError(), "tls_failed"),
                ("request", socket.gaierror(), "dns_failed"),
                ("getresponse", http.client.BadStatusLine("bad"), "http_protocol_error"),
            ):
                with patch.object(engine,"PinnedHTTPS") as conn:
                    getattr(conn.return_value,stage).side_effect=error
                    with self.assertRaisesRegex(engine.ProviderError, "^"+expected+"$"):
                        engine.fetch(url,target,lambda:None)
                    conn.assert_called_once_with("example.org",timeout=10)
                    if stage=="getresponse":
                        conn.return_value.sock.settimeout.assert_called_with(60)
                    conn.return_value.close.assert_called_once()
            with patch.object(engine,"PinnedHTTPS") as conn:
                response=conn.return_value.getresponse.return_value.__enter__.return_value
                response.status=200
                response.getheader.side_effect=lambda key,default=None: default
                response.read1.side_effect=TimeoutError()
                with self.assertRaisesRegex(engine.ProviderError,"^read_timeout$"):
                    engine.fetch(url,target,lambda:None)


    def test_direct_redirect_chain_and_rejections(self):
        from server import engine
        from unittest.mock import patch, MagicMock
        start="https://example.org/book"
        query="?out=epub&md5="+"a"*32

        def mock_conn(status, location=None):
            conn=MagicMock()
            response=conn.getresponse.return_value.__enter__.return_value
            response.status=status
            response.getheader.side_effect=lambda key,default=None: {"Location":location,"Content-Length":"3"}.get(key,default)
            response.read1.side_effect=[b"abc",b""]
            return conn

        with tempfile.TemporaryDirectory() as tmp:
            target=Path(tmp)/"sample"
            first=mock_conn(302,"/convert"+query)
            second=mock_conn(307,"https://files.example.org/file.epub")
            last=mock_conn(200)
            with patch.object(engine,"PinnedHTTPS",side_effect=[first,second,last]) as factory:
                self.assertEqual(engine.fetch(start,target,lambda:None),3)
                self.assertEqual(target.read_bytes(),b"abc")
                self.assertEqual(second.request.call_args.args[:2],("GET","/convert"+query))
                self.assertEqual([c.args[0] for c in factory.call_args_list],["example.org","example.org","files.example.org"])
                for conn in (first,second,last):
                    conn.close.assert_called_once()

            for location,expected in (
                ("http://example.org/file","redirect_not_allowed"),
                ("https://example.org/file?token=secret","redirect_not_allowed"),
                ("https://example.org:8080/file","redirect_not_allowed"),
                ("https://user:pass@example.org/file","redirect_not_allowed"),
                ("https://127.0.0.1/file","redirect_not_allowed"),
                (None,"redirect_invalid"),
                ("/bad\\path","redirect_invalid"),
                ("/book","redirect_loop"),
            ):
                conn=mock_conn(302,location)
                with patch.object(engine,"PinnedHTTPS",return_value=conn) as factory:
                    with self.assertRaisesRegex(engine.ProviderError,"^"+expected+"$"):
                        engine.fetch(start,Path(tmp)/"blocked",lambda:None)
                    factory.assert_called_once()
                    conn.close.assert_called_once()
                    self.assertFalse((Path(tmp)/"blocked").exists())

            chain=[mock_conn(301,"/hop"+str(i)) for i in range(engine.MAX_REDIRECTS+1)]
            with patch.object(engine,"PinnedHTTPS",side_effect=chain) as factory:
                with self.assertRaisesRegex(engine.ProviderError,"^redirect_limit$"):
                    engine.fetch(start,Path(tmp)/"limit",lambda:None)
                self.assertEqual(factory.call_count,engine.MAX_REDIRECTS+1)


    def test_opds_parse_and_search(self):
        from server import opds
        from unittest.mock import patch
        import json
        atom=b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Public domain sample</title><author><name>Author</name></author><link rel="http://opds-spec.org/acquisition/open-access" type="application/epub+zip" href="/sample.epub"/><link rel="http://opds-spec.org/acquisition" type="application/epub+zip" href="https://blocked.example/a.epub"/></entry></feed>"""
        result=opds.parse_feed(atom,"https://example.org/opds")
        self.assertEqual(result["protocol"],"OPDS 1.x")
        self.assertEqual(result["items"][0]["authors"],"Author")
        self.assertEqual(result["items"][0]["files"],[{"format":"epub","url":"https://example.org/sample.epub"},{"format":"epub","url":"https://blocked.example/a.epub"}])
        feed={"publications":[{"metadata":{"title":"Example","author":[{"name":"Author"}]},"links":[{"rel":["http://opds-spec.org/acquisition/open-access"],"type":"application/epub+zip","href":"/book.epub"}]}]}
        self.assertEqual(opds.parse_feed(json.dumps(feed).encode(),"https://example.org/opds")["protocol"],"OPDS 2.0")
        with self.assertRaisesRegex(Exception,"invalid_catalog_feed"):
            opds.parse_feed(b'<!DOCTYPE feed [<!ENTITY x "bad">]><feed>&x;</feed>',"https://example.org")
        config=[{"id":"test","name":"Test","url":"https://example.org/opds","search_template":"https://example.org/search?q={searchTerms}"}]
        with patch.dict("os.environ",{"YABOOKS_OPDS_CATALOGS":json.dumps(config)}):
            cat=opds.catalogs()["test"]
            called=[]
            def fake(url):
                called.append(url)
                return atom
            opds.browse(cat,"a & b",fake)
            self.assertEqual(called,["https://example.org/search?q=a%20%26%20b"])
            with tempfile.TemporaryDirectory() as tmp:
                path=Path(tmp)
                with TestClient(create_app(path)) as client:
                    self.assertEqual(client.get("/api/v1/catalogs").status_code,401)
                    set_password(path/"yabooks.sqlite3",PASSWORD)
                    client.post("/api/v1/auth/login",json={"username":"admin","password":PASSWORD})
                    self.assertEqual(client.get("/api/v1/catalogs").json()["items"][0]["id"],"test")
                    with patch("server.opds.browse",return_value=result):
                        self.assertEqual(client.get("/api/v1/catalogs/test/books?q=example").status_code,200)
                    self.assertEqual(client.get("/api/v1/catalogs/missing/books").status_code,404)


    def test_opds_search_discovery_and_manual_priority(self):
        from server import opds,engine
        import json
        cat={"id":"test","url":"https://example.org/opds/root","search_template":""}
        atom=b'<feed xmlns="http://www.w3.org/2005/Atom"/>'
        root=b'<feed xmlns="http://www.w3.org/2005/Atom"><link rel="search" type="application/opensearchdescription+xml" href="search.xml"/></feed>'
        desc=b'<OpenSearchDescription xmlns="http://a9.com/-/spec/opensearch/1.1/"><Url type="text/html" template="/html?q={searchTerms}"/><Url type="application/atom+xml" template="search?q={searchTerms}&amp;count={count?}"/></OpenSearchDescription>'
        called=[]
        def fetch(url):
            called.append(url)
            return root if url==cat["url"] else desc if url.endswith("/search.xml") else atom
        self.assertEqual(opds.browse(cat,"a & b",fetch)["protocol"],"OPDS 1.x")
        self.assertEqual(called,[cat["url"],"https://example.org/opds/search.xml","https://example.org/opds/search?q=a%20%26%20b&count="])
        called.clear()
        opds.browse({**cat,"search_template":"https://example.org/manual?q={searchTerms}"},"test",fetch)
        self.assertEqual(called,["https://example.org/manual?q=test"])
        for feed in (
            json.dumps({"links":[{"rel":["search"],"type":"application/opds+json","href":"/find?q={searchTerms}"}]}).encode(),
            b'<feed xmlns="http://www.w3.org/2005/Atom"><link rel="search" type="application/atom+xml" href="/find?q={searchTerms}"/></feed>',
        ):
            self.assertEqual(opds.discover_search(cat,"test",lambda _:feed),"https://example.org/find?q=test")
        for href in ("https://other.example/find?q={searchTerms}","http://example.org/find?q={searchTerms}","/find?q={searchTerms}&x={unknown}","/find?q={searchTerms}/{searchTerms}"):
            feed=json.dumps({"links":[{"rel":"search","type":"application/opds+json","href":href}]}).encode()
            with self.assertRaisesRegex(engine.ProviderError,"catalog_search_not_configured"):
                opds.discover_search(cat,"test",lambda _:feed)

    def test_opds_navigation_tokens(self):
        from server import opds, engine
        import json
        catalog={"id":"test","url":"https://example.org/opds","search_template":"https://example.org/search?q={searchTerms}"}
        root=b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Books</title><link rel="subsection" type="application/atom+xml;profile=opds-catalog" href="/books?q=test"/></entry><entry><title>Other</title><link type="application/atom+xml" href="https://other.example/feed"/></entry><link rel="next" type="application/atom+xml" href="?page=2"/></feed>"""
        called=[]
        def fake(url):
            called.append(url)
            return root
        result=opds.browse(catalog,"test",fake)
        token=result["items"][0]["navigation"][0]["token"]
        self.assertNotIn("url",result["items"][0]["navigation"][0])
        self.assertEqual(result["items"][1]["navigation"],[])
        self.assertEqual(result["pages"][0]["rel"],"next")
        opds.browse(catalog,"",fake,token=token)
        self.assertEqual(called[-1],"https://example.org/books?q=test")
        with self.assertRaises(engine.ProviderError):
            opds.browse(catalog,"",fake,token="invalid")
        with self.assertRaises(engine.ProviderError):
            opds.read_token({**catalog,"id":"other"},token)
        feed={"navigation":[{"title":"Section","href":"/section","type":"application/opds+json"}],"links":[{"rel":"next","href":"/page2"}]}
        result=opds.parse_feed(json.dumps(feed).encode(),"https://example.org/opds")
        self.assertEqual(result["items"][0]["navigation"][0]["url"],"https://example.org/section")
        self.assertEqual(result["pages"][0]["rel"],"next")


    def test_authenticated_opds_browse_and_settings(self):
        from unittest.mock import patch
        from server import opds,engine
        import base64
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            db=root/"yabooks.sqlite3"
            with TestClient(create_app(root)) as client:
                set_password(db,PASSWORD)
                client.post("/api/v1/auth/login",json={"username":"admin","password":PASSWORD})
                settings="/api/v1/settings/catalogs"
                cat={"id":"private","name":"Private","url":"https://example.org/opds",
                     "search_template":"","auth_type":"basic","auth_user":"reader","auth_secret":"synthetic password"}
                r=client.post(settings,json={"items":[cat]})
                self.assertEqual(r.status_code,200)
                public=r.json()["items"][0]
                self.assertTrue(public["auth_configured"])
                self.assertNotIn("synthetic password",r.text)
                self.assertNotIn("auth_secret",client.get(settings).json()["items"][0])
                self.assertEqual(client.post(settings,json={"items":[public]}).status_code,200)
                self.assertEqual(client.post(settings,json={"items":[{**public,"url":"https://other.example/opds"}]}).status_code,422)
                saved=opds.saved_catalogs(db)["private"]
                header={"Authorization":"Basic "+base64.b64encode(b"reader:synthetic password").decode()}
                self.assertEqual(opds.auth_headers(saved,cat["url"]),header)
                with self.assertRaisesRegex(engine.ProviderError,"catalog_auth_origin"):
                    opds.auth_headers(saved,"https://other.example/file")
                for mode,expected in (("bearer",{"Authorization":"Bearer key"}),("api_key",{"X-API-Key":"key"})):
                    self.assertEqual(opds.auth_headers({**saved,"auth_type":mode,"auth_secret":"key"},cat["url"]),expected)
                feed=b'<feed xmlns="http://www.w3.org/2005/Atom"><link rel="search" type="application/atom+xml" href="/search?q={searchTerms}"/><entry><title>Book</title><link rel="http://opds-spec.org/acquisition" type="application/epub+zip" href="/book.epub"/></entry></feed>'
                with patch.object(opds,"fetch_feed",return_value=feed) as fetch:
                    check=client.post(settings+"/private/test",json={})
                    self.assertEqual(check.status_code,200)
                    self.assertEqual(check.json()["search_mode"],"auto")
                    fetch.assert_called_with(cat["url"],header)
                    seen=[]
                    def read(url,headers):
                        seen.append((url,headers))
                        return feed
                    result=opds.browse(saved,"test",read)
                    self.assertEqual(len(seen),2)
                    self.assertTrue(all(h==header for _,h in seen))
                    self.assertEqual(result["items"][0]["files"][0]["catalog_id"],"private")
                    r=client.post("/api/v1/downloads",json={"source_url":"https://example.org/book.epub","title":"Book","format":"epub","provider":"direct","catalog_id":"private"})
                    self.assertEqual(r.status_code,201)
                    self.assertNotIn("synthetic password",r.text)
                    self.assertEqual(r.json()["catalog_id"],"private")
                with patch.object(engine,"fetch_one",side_effect=["https://other.example/book.epub",1]) as fetch:
                    with self.assertRaisesRegex(engine.ProviderError,"catalog_auth_origin"):
                        engine.fetch("https://example.org/book.epub",root/"book",lambda:None,catalog=saved)
                    self.assertEqual(fetch.call_count,1)
                    self.assertEqual(fetch.call_args.kwargs["auth"],header)

    def test_catalog_settings_persist_and_validate(self):
        from unittest.mock import patch
        import json
        initial={"id":"initial","name":"Initial","url":"https://example.org/opds","search_template":""}
        updated={"id":"other","name":"Other","url":"https://example.org/feed","search_template":"https://example.org/search?q={searchTerms}"}
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)
            with patch.dict("os.environ",{"YABOOKS_OPDS_CATALOGS":json.dumps([initial])}):
                with TestClient(create_app(path)) as client:
                    self.assertEqual(client.get("/api/v1/settings/catalogs").status_code,401)
                    set_password(path/"yabooks.sqlite3",PASSWORD)
                    client.post("/api/v1/auth/login",json={"username":"admin","password":PASSWORD})
                    token=client.cookies.get(COOKIE)
                    self.assertEqual(client.get("/api/v1/settings/catalogs").json()["items"],[initial])
                    self.assertEqual(client.post("/api/v1/settings/catalogs",json={"items":[updated]},headers={"sec-fetch-site":"cross-site"}).status_code,403)
                    self.assertEqual(client.post("/api/v1/settings/catalogs",json={"items":[{**updated,"url":"http://example.org"}]}).status_code,422)
                    self.assertEqual(client.post("/api/v1/settings/catalogs",json={"items":[updated,updated]}).status_code,422)
                    self.assertEqual(client.post("/api/v1/settings/catalogs",json={"items":[updated]}).status_code,200)
            with patch.dict("os.environ",{"YABOOKS_OPDS_CATALOGS":"[]"}):
                with TestClient(create_app(path)) as client:
                    client.cookies.set(COOKIE,token)
                    self.assertEqual(client.get("/api/v1/settings/catalogs").json()["items"],[updated])
                    self.assertEqual(client.get("/api/v1/catalogs").json()["items"][0]["id"],"other")
                    self.assertEqual(client.post("/api/v1/settings/catalogs",json={"items":[]}).status_code,200)
            with patch.dict("os.environ",{"YABOOKS_OPDS_CATALOGS":json.dumps([initial])}):
                with TestClient(create_app(path)) as client:
                    client.cookies.set(COOKIE,token)
                    self.assertEqual(client.get("/api/v1/catalogs").json()["items"],[])


    def test_catalog_network_retry_and_diagnostics(self):
        from server import opds, engine
        from unittest.mock import patch
        url="https://example.org/opds"
        with patch.object(opds,"fetch_feed_once",side_effect=[engine.ProviderError("connect_timeout"),b"feed"]) as fetch, patch.object(opds.time,"sleep") as sleep:
            self.assertEqual(opds.fetch_feed(url),b"feed")
            self.assertEqual(fetch.call_count,2)
            sleep.assert_called_once_with(2)
        for code,count in (("connect_timeout",2),("tls_failed",1),("non_public_address",1),("catalog_http_429",1)):
            with patch.object(opds,"fetch_feed_once",side_effect=engine.ProviderError(code)) as fetch, patch.object(opds.time,"sleep"):
                with self.assertRaisesRegex(engine.ProviderError,"^"+code+"$"):
                    opds.fetch_feed(url)
                self.assertEqual(fetch.call_count,count)
        with patch.object(engine,"PinnedHTTPS") as factory:
            conn=factory.return_value
            conn.getresponse.side_effect=TimeoutError()
            with self.assertRaisesRegex(engine.ProviderError,"^catalog_response_timeout$"):
                opds.fetch_feed_once(url)
            factory.assert_called_once_with("example.org",timeout=20)
            conn.sock.settimeout.assert_called_once_with(45)
            conn.close.assert_called_once()
        with patch.object(engine,"PinnedHTTPS") as factory:
            response=factory.return_value.getresponse.return_value.__enter__.return_value
            response.status=200
            response.getheader.return_value="identity"
            response.read.side_effect=TimeoutError()
            with self.assertRaisesRegex(engine.ProviderError,"^catalog_read_timeout$"):
                opds.fetch_feed_once(url)


    def test_epub_metadata_and_existing_file(self):
        import zipfile
        from server import metadata, queue
        from server.app import initialize
        from urllib.parse import unquote
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)
            with TestClient(create_app(path)) as client:
                db=path/"yabooks.sqlite3"
                job=queue.create(db,"https://example.org/sample.epub","Original","epub","direct")
                queue.claim(db)
                target=path/"results"/(job["id"]+".epub")
                with zipfile.ZipFile(target,"w") as z:
                    z.writestr("META-INF/container.xml",'<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OPS/book.opf"/></rootfiles></container>')
                    z.writestr("OPS/book.opf",'<package xmlns="http://www.idpf.org/2007/opf" xmlns:dc="http://purl.org/dc/elements/1.1/"><metadata><dc:title>Книга</dc:title><dc:creator>Автор</dc:creator><meta name="calibre:series" content="Цикл"/><meta name="calibre:series_index" content="1.5"/></metadata></package>')
                queue.finish(db,job["id"],"completed",target.stat().st_size)
                original=target.read_bytes()
                data=metadata.read_epub(target)
                self.assertEqual(data,{"book_title":"Книга","authors":"Автор","series":"Цикл","series_index":"1.5"})
                url="/api/v1/downloads/"+job["id"]
                self.assertEqual(client.post(url+"/metadata/refresh",json={}).status_code,401)
                set_password(db,PASSWORD)
                client.post("/api/v1/auth/login",json={"username":"admin","password":PASSWORD})
                res=client.post(url+"/metadata/refresh",json={})
                self.assertEqual(res.status_code,200)
                self.assertEqual(res.json()["book_title"],"Книга")
                response=client.get(url+"/file")
                self.assertEqual(response.content,original)
                self.assertIn("Автор - Книга.epub",unquote(response.headers["content-disposition"]))
                self.assertEqual(target.read_bytes(),original)
                self.assertNotIn("/",metadata.attachment_name({**job,"book_title":"../../evil","authors":""}))
                self.assertEqual(metadata.attachment_name({**job,"book_title":"CON","authors":""}),job["id"]+".epub")

    def test_metadata_invalid_xml_is_optional(self):
        import zipfile
        from server import metadata
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"bad.epub"
            with zipfile.ZipFile(path,"w") as z:
                z.writestr("META-INF/container.xml",'<!DOCTYPE container [<!ENTITY x "bad">]><container>&x;</container>')
            self.assertFalse(any(metadata.read_epub(path).values()))


    def test_local_cover_and_bulk_metadata(self):
        import io
        import zipfile
        from PIL import Image
        from server import queue, covers
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            with TestClient(create_app(root)) as client:
                db=root/"yabooks.sqlite3"
                job=queue.create(db,"https://example.org/authorized.epub","","epub","direct")
                queue.claim(db)
                path=root/"results"/(job["id"]+".epub")
                image=io.BytesIO()
                Image.new("RGB",(800,1000),"blue").save(image,"PNG")
                with zipfile.ZipFile(path,"w") as z:
                    z.writestr("META-INF/container.xml",'<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OPS/book.opf"/></rootfiles></container>')
                    z.writestr("OPS/book.opf",'<package xmlns="http://www.idpf.org/2007/opf" xmlns:dc="http://purl.org/dc/elements/1.1/"><metadata><dc:title>Sample</dc:title><meta name="cover" content="c"/></metadata><manifest><item id="c" href="cover.png" media-type="image/png"/></manifest></package>')
                    z.writestr("OPS/cover.png",image.getvalue())
                original=path.read_bytes()
                queue.finish(db,job["id"],"completed",len(original))
                url="/api/v1/downloads/"+job["id"]+"/cover"
                self.assertEqual(client.get(url).status_code,401)
                self.assertEqual(client.post("/api/v1/metadata/refresh-batch",json={}).status_code,401)
                set_password(db,PASSWORD)
                client.post("/api/v1/auth/login",json={"username":"admin","password":PASSWORD})
                result=client.get(url)
                self.assertEqual(result.status_code,200)
                self.assertEqual(result.headers["content-type"],"image/jpeg")
                with Image.open(io.BytesIO(result.content)) as im:
                    self.assertLessEqual(max(im.size),512)
                self.assertEqual(len(list((root/"covers").glob("*.jpg"))),1)
                self.assertEqual(client.get(url).content,result.content)
                self.assertEqual(client.post("/api/v1/metadata/refresh-batch",json={},headers={"sec-fetch-site":"cross-site"}).status_code,403)
                self.assertEqual(client.post("/api/v1/metadata/refresh-batch",json={}).json(),{"updated":1,"skipped":0,"next":None})
                self.assertEqual(queue.get(db,job["id"])["book_title"],"Sample")
                self.assertEqual(path.read_bytes(),original)
                bad=root/"bad.epub"
                with zipfile.ZipFile(bad,"w") as z:
                    z.writestr("META-INF/container.xml", "<container/>")
                self.assertIsNone(covers.extract(bad))


    def test_ui_tabs_and_job_scopes(self):
        from server import queue, opds
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)
            with TestClient(create_app(path)) as client:
                db=path/"yabooks.sqlite3"
                first=queue.create(db,"https://example.org/a.epub","Active","epub")
                second=queue.create(db,"https://example.org/b.epub","Canceled","epub")
                queue.transition(db,second["id"],"cancel")
                self.assertEqual(client.get("/api/v1/downloads?scope=history").status_code,401)
                set_password(db,PASSWORD)
                client.post("/api/v1/auth/login",json={"username":"admin","password":PASSWORD})
                self.assertEqual(client.get("/api/v1/downloads?scope=active").json()["total"],1)
                self.assertEqual(client.get("/api/v1/downloads?scope=history").json()["items"][0]["id"],second["id"])
                self.assertEqual(client.get("/api/v1/downloads?scope=history&status=queued").json()["total"],0)
                self.assertEqual(client.get("/api/v1/downloads").json()["total"],2)
                self.assertEqual(client.get("/api/v1/downloads?scope=invalid").status_code,422)
                html=client.get("/").text
                for tab in ("yandex","search","direct","downloads","settings"):
                    self.assertIn('data-tab="'+tab+'"',html)
                    self.assertIn('id="tab-'+tab+'"',html)
                self.assertEqual(opds.navigation("author","application/atom+xml","/a","https://example.org/opds")["label"],"Автор")
                self.assertEqual(opds.navigation("subsection","application/atom+xml","/a","https://example.org/opds","Named")["label"],"Named")


    def test_profiles_persist_and_prevent_completed_duplicates(self):
        from server import queue
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)
            with TestClient(create_app(path)) as client:
                db=path/"yabooks.sqlite3"
                self.assertEqual(client.get("/api/v1/profiles").status_code,401)
                set_password(db,PASSWORD)
                client.post("/api/v1/auth/login",json={"username":"admin","password":PASSWORD})
                token=client.cookies.get(COOKIE)
                initial=client.get("/api/v1/profiles").json()
                self.assertEqual(initial["default_id"],"epub")
                self.assertEqual(len(initial["items"]),2)
                config={"items":[{"id":"custom","name":"Custom EPUB","format":"epub","skip_completed":True}],"default_id":"custom"}
                self.assertEqual(client.post("/api/v1/settings/profiles",json=config,headers={"sec-fetch-site":"cross-site"}).status_code,403)
                self.assertEqual(client.post("/api/v1/settings/profiles",json={**config,"default_id":"missing"}).status_code,422)
                self.assertEqual(client.post("/api/v1/settings/profiles",json=config).status_code,200)
                url="https://example.org/authorized.epub"
                job=queue.create(db,url,"Sample","epub","direct")
                queue.claim(db)
                queue.finish(db,job["id"],"completed",100)
                payload={"source_url":url,"format":"epub","provider":"direct","profile_id":"custom"}
                with patch("server.engine.Worker.loop",return_value=None):
                    self.assertEqual(client.post("/api/v1/downloads",json=payload).status_code,409)
                    self.assertEqual(client.post("/api/v1/downloads",json={**payload,"format":"cbz"}).status_code,422)
                    self.assertEqual(client.post("/api/v1/downloads",json={**payload,"profile_id":"missing"}).status_code,422)
                    config["items"][0]["skip_completed"]=False
                    self.assertEqual(client.post("/api/v1/settings/profiles",json=config).status_code,200)
                    self.assertEqual(client.post("/api/v1/downloads",json=payload).status_code,201)
                    self.assertEqual(client.post("/api/v1/downloads",json=payload).status_code,409)
            with TestClient(create_app(path)) as client:
                client.cookies.set(COOKIE,token)
                self.assertEqual(client.get("/api/v1/profiles").json(),config)
                self.assertIn('id="profile"',client.get("/").text)


    def test_bookorbit_audio_export(self):
        import zipfile
        from unittest.mock import patch
        from server import integration, queue, storage
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            mounted=root/"mounted"
            mounted.mkdir()
            drop=root/"drop"
            drop.mkdir()
            with patch.object(storage,"ROOT",mounted), patch.object(storage,"EXPORT_ROOT",drop), TestClient(create_app(root)) as client:
                db=root/"yabooks.sqlite3"
                set_password(db,PASSWORD)
                client.post("/api/v1/auth/login",json={"username":"admin","password":PASSWORD})
                settings="/api/v1/settings/storage"
                self.assertEqual(client.get(settings).json()["settings"]["export_audio"],"")
                self.assertEqual(client.post(settings,json={"export_audio":"/storage/library","export":"/storage/library"}).status_code,200)
                self.assertEqual(client.post(settings,json={"export_audio":"/bookorbit-drop/Audio","export":"/bookorbit-drop"}).status_code,200)
                self.assertTrue((drop/"Audio").is_dir())
                self.assertEqual(client.post(settings,json={"export_audio":"/bookorbit-drop/Audio","export":"/bookorbit-drop"}).status_code,200)
                self.assertTrue(client.get("/api/v1/settings/integration").json()["audio_export_enabled"])
                self.assertEqual(client.get(settings+"/browse",params={"path":"/","role":"export_audio"}).json()["items"][0]["path"],"/storage")
                def completed(fmt,title,entries=None):
                    j=queue.create(db,"https://example.org/"+title,title,fmt)
                    queue.claim(db,("pending",))
                    src=root/"results"/(j["id"]+(".zip" if fmt!="m4b" else ".m4b"))
                    if entries is not None:
                        with zipfile.ZipFile(src,"w") as z:
                            for name,data in entries:
                                z.writestr(name,data)
                    else:
                        src.write_bytes(b"completed M4B fixture")
                    queue.finish(db,j["id"],"completed",src.stat().st_size,metadata={"book_title":title,"authors":"Автор","series":"Серия","series_index":"1"})
                    return j,src
                for fmt in ("m4a","mp3","m4b"):
                    entries=None if fmt=="m4b" else [("01."+fmt,b"first"),("02."+fmt,b"second"),("cover.jpg",b"cover"),("metadata.json",b"{}")]
                    job,src=completed(fmt,"Книга "+fmt,entries)
                    url="/api/v1/exports/"+job["id"]
                    result=client.post(url,json={})
                    self.assertEqual(result.status_code,200,result.text)
                    self.assertEqual(result.json()["filename"],"Автор/Серия/01. Книга "+fmt)
                    folder=drop/"Audio"/result.json()["filename"]
                    self.assertEqual((folder/("01."+fmt)).read_bytes(),b"completed M4B fixture" if fmt=="m4b" else b"first")
                    if entries:
                        self.assertEqual((folder/("02."+fmt)).read_bytes(),b"second")
                        self.assertEqual((folder/"cover.jpg").read_bytes(),b"cover")
                        self.assertFalse((folder/"metadata.json").exists())
                    self.assertTrue(src.exists())
                    self.assertTrue(client.post(url,json={}).json()["already_exported"])
                bad,src=completed("mp3","Bad",[("../escape.mp3",b"bad"),("01.mp3",b"ok")])
                self.assertEqual(client.post("/api/v1/exports/"+bad["id"],json={}).status_code,409)
                self.assertFalse((drop/"Audio"/"Автор"/"Серия"/"01. Bad").exists())
                self.assertFalse(list(drop.rglob(".yabooks-*")))
                conflict,src=completed("mp3","Conflict",[("01.mp3",b"new")])
                existing=drop/"Audio"/"Автор"/"Серия"/"01. Conflict"
                existing.mkdir()
                self.assertEqual(client.post("/api/v1/exports/"+conflict["id"],json={}).status_code,409)
                self.assertEqual(list(existing.iterdir()),[])
                key=client.post("/api/v1/settings/integration/key",json={}).json()["key"]
                client.cookies.clear()
                self.assertEqual(client.post("/api/v1/integration/jobs/"+conflict["id"]+"/export",headers={"Authorization":"Bearer "+key},json={}).status_code,404)
                self.assertEqual(client.post("/api/v1/exports/"+conflict["id"],json={}).status_code,401)

    def test_export_templates_and_preview(self):
        from server import export_naming, storage, queue
        from unittest.mock import patch
        sample={"authors":"Автор","series":"Серия","series_index":"3","title":"Книга"}
        self.assertEqual(export_naming.render("{author}/{series}/{book}",sample,"epub"),("Автор","Серия","03. Книга.epub"))
        self.assertEqual(export_naming.render("{series}/{book}",{**sample,"series":""},"audio"),("Книга",))
        self.assertEqual(export_naming.render("{author} - {title}",{**sample,"authors":""},"epub"),("Книга.epub",))
        for bad in ("/{title}","../{title}","{unknown}/{title}","{author}","{title}//{title}","{title}\\evil"):
            with self.assertRaises(ValueError):
                export_naming.validate(bad)
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            drop=root/"drop"
            drop.mkdir()
            with patch.object(storage,"EXPORT_ROOT",drop), TestClient(create_app(root)) as client:
                db=root/"yabooks.sqlite3"
                endpoint="/api/v1/settings/export/preview"
                self.assertEqual(client.get(endpoint,params={"kind":"epub","template":"{title}"}).status_code,401)
                set_password(db,PASSWORD)
                client.post("/api/v1/auth/login",json={"username":"admin","password":PASSWORD})
                preview=client.get(endpoint,params={"kind":"epub","template":"{series}/{book}"})
                self.assertEqual(preview.status_code,200)
                self.assertEqual(preview.json()["without_series"],"Срыв.epub")
                self.assertEqual(client.get(endpoint,params={"kind":"audio","template":"../{title}"}).status_code,422)
                url="/api/v1/settings/storage"
                settings={"export":"/bookorbit-drop","export_audio":"/bookorbit-drop",
                          "export_template":"EPUB/{series}/{book}","export_audio_template":"Audio/{title}"}
                self.assertEqual(client.post(url,json=settings).status_code,200)
                self.assertEqual(client.get(url).json()["settings"]["export_template"],settings["export_template"])
                self.assertEqual(client.post(url,json={**settings,"export_template":"../{title}"}).status_code,422)
                job=queue.create(db,"https://example.org/book","Книга","epub")
                queue.claim(db,("pending",))
                src=root/"results"/(job["id"]+".epub")
                src.write_bytes(b"fixture")
                queue.finish(db,job["id"],"completed",src.stat().st_size,metadata={"book_title":"Книга","authors":"Автор","series":"Серия","series_index":"3"})
                result=client.post("/api/v1/exports/"+job["id"],json={})
                self.assertEqual(result.status_code,200,result.text)
                self.assertEqual(result.json()["filename"],"EPUB/Серия/03. Книга.epub")
                self.assertEqual((drop/result.json()["filename"]).read_bytes(),b"fixture")

    def test_configurable_export_layout_and_epub_copy_without_hardlink(self):
        import zipfile
        from unittest.mock import patch
        from server import queue, storage
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            drop=root/"drop"
            drop.mkdir()
            with patch.object(storage,"EXPORT_ROOT",drop), TestClient(create_app(root)) as client:
                db=root/"yabooks.sqlite3"
                set_password(db,PASSWORD)
                client.post("/api/v1/auth/login",json={"username":"admin","password":PASSWORD})
                url="/api/v1/settings/storage"
                def completed(fmt,title,series="Серия"):
                    j=queue.create(db,"https://example.org/"+title,title,fmt)
                    queue.claim(db,("pending",))
                    src=root/"results"/(j["id"]+(".epub" if fmt=="epub" else ".zip"))
                    if fmt=="epub":
                        src.write_bytes(b"completed EPUB fixture")
                    else:
                        with zipfile.ZipFile(src,"w") as z:
                            z.writestr("01.mp3",b"chapter")
                    queue.finish(db,j["id"],"completed",src.stat().st_size,metadata={"book_title":title,"authors":"Автор","series":series,"series_index":"2"})
                    return j,src
                for layout,title,epub_name,audio_name in (
                    ("flat","Первая","Автор - Первая.epub","Первая"),
                    ("author_book","Вторая","Автор/Вторая/Вторая.epub","Автор/Вторая"),
                    ("author_series_book","Третья","Автор/Серия/02. Третья/02. Третья.epub","Автор/Серия/02. Третья"),
                ):
                    settings={"export":"/bookorbit-drop","export_audio":"/bookorbit-drop","export_layout":layout,"export_audio_layout":layout}
                    self.assertEqual(client.post(url,json=settings).status_code,200)
                    self.assertEqual(client.get(url).json()["settings"]["export_layout"],layout)
                    job,src=completed("epub",title)
                    endpoint="/api/v1/exports/"+job["id"]
                    with patch("os.link",side_effect=AssertionError("Hardlinks forbidden")):
                        result=client.post(endpoint,json={})
                    self.assertEqual(result.status_code,200,result.text)
                    self.assertEqual(result.json()["filename"],epub_name)
                    self.assertEqual((drop/epub_name).read_bytes(),src.read_bytes())
                    self.assertTrue(client.post(endpoint,json={}).json()["already_exported"])
                    audio,src=completed("mp3",title+" аудио")
                    result=client.post("/api/v1/exports/"+audio["id"],json={})
                    self.assertEqual(result.status_code,200,result.text)
                    self.assertEqual(result.json()["filename"],audio_name+" аудио")
                    self.assertEqual((drop/(audio_name+" аудио")/"01.mp3").read_bytes(),b"chapter")
                job,src=completed("epub","Без серии","")
                result=client.post("/api/v1/exports/"+job["id"],json={})
                self.assertEqual(result.status_code,200,result.text)
                self.assertEqual(result.json()["filename"],"Автор/Без серии/Без серии.epub")
                job,src=completed("epub","Конфликт","")
                conflict=drop/"Автор"/"Конфликт"/"Конфликт.epub"
                conflict.parent.mkdir()
                conflict.write_bytes(b"existing")
                self.assertEqual(client.post("/api/v1/exports/"+job["id"],json={}).status_code,409)
                self.assertEqual(conflict.read_bytes(),b"existing")
                self.assertFalse(list(drop.rglob(".yabooks-*")))
                self.assertEqual(client.post(url,json={"export_layout":"../../evil"}).status_code,422)

    def test_manual_repeat_export_uses_current_template(self):
        import zipfile
        from unittest.mock import patch
        from server import integration, queue, storage
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            drop=root/"drop"
            drop.mkdir()
            with patch.object(storage,"EXPORT_ROOT",drop), TestClient(create_app(root)) as client:
                db=root/"yabooks.sqlite3"
                set_password(db,PASSWORD)
                client.post("/api/v1/auth/login",json={"username":"admin","password":PASSWORD})
                settings={"export":"/bookorbit-drop","export_audio":"/bookorbit-drop",
                          "export_template":"New/{title}","export_audio_template":"Audio/{title}"}
                self.assertEqual(client.post("/api/v1/settings/storage",json=settings).status_code,200)
                for fmt,title,target in (("epub","Книга","New/Книга.epub"),("mp3","Аудио","Audio/Аудио")):
                    job=queue.create(db,"https://example.org/"+fmt,title,fmt)
                    queue.claim(db,("pending",))
                    src=root/"results"/(job["id"]+(".epub" if fmt=="epub" else ".zip"))
                    if fmt=="epub":
                        src.write_bytes(b"fixture")
                    else:
                        with zipfile.ZipFile(src,"w") as z:
                            z.writestr("01.mp3",b"chapter")
                    queue.finish(db,job["id"],"completed",src.stat().st_size)
                    oldname="Old ["+job["id"]+"].epub"
                    with sqlite3.connect(db) as conn:
                        conn.execute("INSERT INTO exports VALUES (?,?,?)",(job["id"],oldname,1))
                    url="/api/v1/exports/"+job["id"]
                    self.assertEqual(client.post(url,json={}).json()["filename"],oldname)
                    self.assertFalse((drop/target).exists())
                    result=client.post(url+"?repeat=true",json={})
                    self.assertEqual(result.status_code,200,result.text)
                    self.assertFalse(result.json()["already_exported"])
                    self.assertEqual(result.json()["filename"],target)
                    actual=drop/target if fmt=="epub" else drop/target/"01.mp3"
                    expected=b"fixture" if fmt=="epub" else b"chapter"
                    self.assertEqual(actual.read_bytes(),expected)
                    self.assertEqual(integration.export_status(db,job["id"])["filename"],target)
                    self.assertEqual(client.post(url+"?repeat=true",json={}).status_code,409)
                    self.assertEqual(actual.read_bytes(),expected)
                    actual.unlink()
                    if fmt=="mp3":
                        (drop/target).rmdir()
                    self.assertTrue(client.post(url,json={}).json()["already_exported"])
                    self.assertEqual(client.post(url+"?repeat=true",json={}).status_code,200)
                    self.assertEqual(actual.read_bytes(),expected)
                    self.assertTrue(src.exists())
                self.assertFalse(list(drop.rglob(".yabooks-*")))

    def test_integration_key_scope_and_export(self):
        from server import integration, queue
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)
            drop=path/"drop"
            drop.mkdir()
            with TestClient(create_app(path)) as client:
                db=path/"yabooks.sqlite3"
                self.assertEqual(client.get("/api/v1/integration/catalogs").status_code,401)
                self.assertEqual(client.post("/api/v1/settings/integration/key",json={}).status_code,401)
                set_password(db,PASSWORD)
                client.post("/api/v1/auth/login",json={"username":"admin","password":PASSWORD})
                key=client.post("/api/v1/settings/integration/key",json={}).json()["key"]
                with sqlite3.connect(db) as conn:
                    self.assertNotEqual(conn.execute("SELECT value FROM metadata WHERE key='integration_key'").fetchone()[0],key)
                headers={"Authorization":"Bearer "+key}
                private=queue.create(db,"https://example.org/private.epub","Private","epub")
                client.cookies.clear()
                self.assertEqual(client.get("/api/v1/integration/catalogs",headers=headers).status_code,200)
                self.assertEqual(client.get("/api/v1/settings/integration",headers=headers).status_code,401)
                self.assertEqual(client.get("/api/v1/integration/jobs/"+private["id"],headers=headers).status_code,404)
                with patch("server.engine.Worker.loop",return_value=None):
                    res=client.post("/api/v1/integration/jobs",headers=headers,json={"source_url":"https://example.org/authorized.epub","title":"Sample","format":"epub","provider":"direct"})
                self.assertEqual(res.status_code,201)
                job=res.json()
                url="/api/v1/integration/jobs/"+job["id"]
                self.assertEqual(client.get(url,headers=headers).status_code,200)
                self.assertEqual(client.post(url+"/export",headers=headers,json={}).status_code,409)
                queue.claim(db)
                original=path/"results"/(job["id"]+".epub")
                original.write_bytes(b"test fixture")
                queue.finish(db,job["id"],"completed",original.stat().st_size)
                with patch.object(integration,"export_dir",return_value=drop):
                    self.assertEqual(client.post(url+"/export",headers=headers,json={}).status_code,200)
                    first=client.get(url,headers=headers).json()["export"]
                    target=drop/first["filename"]
                    self.assertEqual(target.read_bytes(),original.read_bytes())
                    self.assertEqual(client.post(url+"/export",headers=headers,json={}).json()["already_exported"],True)
                    target.unlink()
                    self.assertTrue(client.post(url+"/export",headers=headers,json={}).json()["already_exported"])
                    self.assertEqual(list(drop.iterdir()),[])
                    self.assertTrue(original.exists())
                client.post("/api/v1/auth/login",json={"username":"admin","password":PASSWORD})
                replacement=client.post("/api/v1/settings/integration/key",json={}).json()["key"]
                self.assertNotEqual(key,replacement)
                self.assertEqual(client.get(url,headers=headers).status_code,401)
                client.post("/api/v1/settings/integration/revoke",json={})
                self.assertEqual(client.get(url,headers={"Authorization":"Bearer "+replacement}).status_code,401)


    def test_yandex_opt_in_and_worker(self):
        import zipfile
        from server import yandex, queue, engine
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)
            with TestClient(create_app(path)) as client:
                db=path/"yabooks.sqlite3"
                set_password(db,PASSWORD)
                client.post("/api/v1/auth/login",json={"username":"admin","password":PASSWORD})
                payload={"source_url":"https://books.yandex.ru/books/sample123","format":"epub","provider":"yandex","export_authorized":True}
                self.assertEqual(client.post("/api/v1/downloads",json=payload).status_code,422)
                with patch.object(yandex,"enabled",return_value=True),patch.object(yandex,"configured",return_value=True):
                    self.assertEqual(client.post("/api/v1/downloads",json={**payload,"export_authorized":False}).status_code,422)
                    self.assertEqual(client.post("/api/v1/downloads",json={**payload,"source_url":"https://evil.example/books/sample123"}).status_code,422)
                    res=client.post("/api/v1/downloads",json=payload)
                    self.assertEqual(res.status_code,201)
                    jid=res.json()["id"]
                    self.assertIsNone(queue.claim(db))
                    def fake(url,target,check):
                        with zipfile.ZipFile(target,"w") as z:
                            z.writestr("mimetype","application/epub+zip")
                            z.writestr("META-INF/container.xml","<container/>")
                        return target.stat().st_size
                    with patch.object(yandex,"fetch",side_effect=fake):
                        self.assertTrue(engine.Worker(db).run_once())
                    self.assertEqual(queue.get(db,jid)["status"],"completed")
                    self.assertTrue((path/"results"/(jid+".epub")).exists())

    def test_schema5_provider_upgrade_preserves_rows(self):
        from server.app import initialize
        from server import queue
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"yabooks.sqlite3"
            with sqlite3.connect(p) as db:
                db.execute("CREATE TABLE jobs(id TEXT PRIMARY KEY,source_url TEXT,title TEXT,format TEXT,status TEXT,created_at INTEGER,updated_at INTEGER,provider TEXT CHECK(provider IN ('direct','pending')),size_bytes INTEGER,error TEXT,book_title TEXT,authors TEXT,series TEXT,series_index TEXT)")
                db.execute("INSERT INTO jobs VALUES ('old','https://example.org/a','T','epub','completed',1,2,'direct',42,'','Book','Author','Series','3')")
                db.execute("PRAGMA user_version=5")
            initialize(p)
            old=queue.get(p,"old")
            self.assertEqual((old["book_title"],old["authors"],old["series"],old["series_index"]),("Book","Author","Series","3"))
            self.assertEqual(old["size_bytes"],42)
            initialize(p)
            self.assertEqual(queue.get(p,"old"),old)
            self.assertEqual(queue.create(p,"https://books.yandex.ru/books/sample123","","epub","yandex")["provider"],"yandex")


    def test_refactor_yandex_primary_and_provider_status(self):
        from unittest.mock import patch
        from server import yandex
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)
            with TestClient(create_app(path)) as client:
                set_password(path/"yabooks.sqlite3",PASSWORD)
                client.post("/api/v1/auth/login",json={"username":"admin","password":PASSWORD})
                html=client.get("/").text
                self.assertIn('id="yandexadd"',html)
                self.assertIn("showTab(location.hash.slice(1)||'yandex')",html)
                self.assertLess(html.index('data-tab="yandex"'),html.index('data-tab="search"'))
                with patch.object(yandex,"enabled",return_value=True),patch.object(yandex,"configured",return_value=False):
                    self.assertFalse(client.get("/api/v1/providers").json()["yandex"]["enabled"])
                with patch.object(yandex,"enabled",return_value=True),patch.object(yandex,"configured",return_value=True):
                    self.assertTrue(client.get("/api/v1/providers").json()["yandex"]["enabled"])


    def test_yandex_token_lifecycle_and_metadata(self):
        import httpx
        import os
        from server import yandex
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)
            tokenfile=path/"secrets"/"yandex"/"token.txt"
            endpoint="/api/v1/yandex/token"
            token="synthetic-test-secret-012345"
            with patch.object(yandex,"TOKEN",tokenfile),patch.object(yandex,"enabled",return_value=True):
                with TestClient(create_app(path)) as client:
                    self.assertEqual(client.post(endpoint,json={"token":token}).status_code,401)
                    set_password(path/"yabooks.sqlite3",PASSWORD)
                    client.post("/api/v1/auth/login",json={"username":"admin","password":PASSWORD})
                    self.assertEqual(client.post(endpoint,json={"token":token},headers={"sec-fetch-site":"cross-site"}).status_code,403)
                    invalid=client.post(endpoint,json={"token":"invalid secret"})
                    self.assertEqual(invalid.status_code,422)
                    self.assertNotIn("invalid secret",invalid.text)
                    self.assertEqual(client.post(endpoint,json={"token":token}).json(),{"configured":True})
                    self.assertEqual(tokenfile.stat().st_mode & 0o777,0o600)
                    self.assertEqual(tokenfile.parent.stat().st_mode & 0o777,0o700)
                    self.assertEqual(yandex.read_token(),token)
                    self.assertNotIn(token,client.get("/api/v1/yandex/status").text)
                    def handler(request):
                        self.assertEqual(request.url.host,"api.bookmate.yandex.net")
                        self.assertEqual(request.headers["auth-token"],token)
                        return httpx.Response(200,json={"book":{"title":"Sample","authors":[{"name":"Author"}],"can_be_read":True}})
                    result=yandex.inspect_book("https://books.yandex.ru/books/sample123",httpx.MockTransport(handler))
                    self.assertEqual(result["title"],"Sample")
                    self.assertEqual(result["authors"],"Author")
                    self.assertTrue(result["can_be_read"])
                    with self.assertRaisesRegex(yandex.AdapterError,"yandex_auth_required"):
                        yandex.inspect_book("https://books.yandex.ru/books/sample123",httpx.MockTransport(lambda r:httpx.Response(401)))
                    with self.assertRaisesRegex(yandex.AdapterError,"yandex_http_redirect"):
                        yandex.inspect_book("https://books.yandex.ru/books/sample123",httpx.MockTransport(lambda r:httpx.Response(302,headers={"location":"https://example.org"})))
                    with patch.object(yandex,"inspect_book",return_value=result):
                        self.assertEqual(client.post("/api/v1/yandex/inspect",json={"source_url":"https://books.yandex.ru/books/sample123"}).json(),result)
                    self.assertTrue(client.post(endpoint,json={"token":"replacement-token"}).json()["configured"])
                    self.assertEqual(yandex.read_token(),"replacement-token")
                    self.assertEqual(client.post(endpoint+"/remove",json={}).json(),{"configured":False})
                    self.assertFalse(tokenfile.exists())
                    self.assertFalse(yandex.configured())


    def test_native_yandex_transport_without_cli(self):
        import asyncio
        import httpx
        from unittest.mock import patch
        from server import yandex, engine, prepare_epub, prepare_cbz, prepare_audio
        token = "synthetic-token"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for path, kind, fmt in (("books", "book", "epub"), ("comicbooks", "comicbook", "cbz"), ("audiobooks", "audiobook", "m4b")):
                calls = []
                def handle(request):
                    self.assertEqual(request.url.host, "api.bookmate.yandex.net")
                    self.assertEqual(request.headers["auth-token"], token)
                    calls.append(request.url.path)
                    if request.url.path.endswith("/metadata.json"):
                        return httpx.Response(200, json={"uris":{"zip":"https://api.bookmate.yandex.net/archive"}})
                    if request.url.path.endswith("/content/v4") or request.url.path=="/archive":
                        return httpx.Response(200,content=b"synthetic archive")
                    return httpx.Response(200,json={kind:{"title":"Title","authors":[{"name":"Author"}],
                        "can_be_read":True,"series_list":[{"title":"Series","position":2}]}})
                target=root/(fmt+".fixture")
                with patch.object(yandex,"read_token",return_value=token),patch.object(engine,"normalize_epub"),patch.object(prepare_epub,"prepare") as epub,patch.object(prepare_cbz,"prepare") as cbz,patch.object(yandex,"export_audio",return_value=0) as audio:
                    self.assertTrue(yandex.configured())
                    result=asyncio.run(yandex.export_epub("https://books.yandex.ru/"+path+"/sample123",target,fmt,transport=httpx.MockTransport(handle)))
                    self.assertEqual(result,0)
                    self.assertEqual(calls[0],"/api/v5/"+path+"/sample123")
                    if fmt=="epub":
                        self.assertEqual(calls[-1],"/api/v5/books/sample123/content/v4")
                        details=epub.call_args.args[1]
                    elif fmt=="cbz":
                        self.assertEqual(calls[-1],"/archive")
                        details=cbz.call_args.args[1]
                    else:
                        details=audio.call_args.args[2]
                    self.assertEqual(details["authors"],["Author"])
                    self.assertEqual(details["series_list"],[{"title":"Series","position_label":"2"}])
            for status, code in ((401,33),(403,34),(302,6),(429,15)):
                with patch.object(yandex,"read_token",return_value=token):
                    self.assertEqual(asyncio.run(yandex.export_epub("https://books.yandex.ru/books/sample123",root/"blocked","epub",
                        transport=httpx.MockTransport(lambda r:httpx.Response(status,headers={"Location":"https://other.example/"})))),code)
            with patch.object(yandex,"read_token",return_value=token):
                self.assertEqual(asyncio.run(yandex.export_epub("https://books.yandex.ru/books/sample123",root/"denied","epub",
                    transport=httpx.MockTransport(lambda r:httpx.Response(200,json={"book":{"title":"Denied","can_be_read":False}})))),3)

    def test_yandex_validation_diagnostics(self):
        import zipfile
        from unittest.mock import patch, Mock
        from server import engine, yandex, queue
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            malformed=root/"notzip"
            malformed.write_bytes(b"<html>error</html>")
            missing=root/"missing.epub"
            with zipfile.ZipFile(missing,"w") as z:
                z.writestr("chapter.xhtml","chapter")
            protected=root/"protected.epub"
            with zipfile.ZipFile(protected,"w") as z:
                z.writestr("mimetype","application/epub+zip")
                z.writestr("META-INF/container.xml","<container/>")
                z.writestr("META-INF/encryption.xml","<encryption/>")
            for file,code in [(malformed,"invalid_archive"),(missing,"epub_missing_container"),(protected,"encrypted_epub_unsupported")]:
                with self.assertRaisesRegex(engine.ProviderError,code):
                    engine.validate(file,"epub",lambda:None)
                rc=yandex.VALIDATION_EXIT[code]
                self.assertEqual(yandex.EXIT_ERRORS[rc],code)
                process=Mock()
                process.poll.return_value=rc
                process.returncode=rc
                with patch.object(yandex,"enabled",return_value=True),patch.object(yandex,"configured",return_value=True),patch.object(yandex.subprocess,"Popen",return_value=process):
                    target=root/"result.part"
                    with self.assertRaisesRegex(yandex.AdapterError,code):
                        yandex.fetch("https://books.yandex.ru/books/sample123",target,lambda:None)
                    self.assertFalse(target.exists())
            with TestClient(create_app(root)):
                db=root/"yabooks.sqlite3"
                job=queue.create(db,"https://books.yandex.ru/books/sample123","Sample","epub","yandex")
                with patch.object(yandex,"enabled",return_value=True),patch.object(yandex,"fetch",side_effect=yandex.AdapterError("encrypted_epub_unsupported")):
                    self.assertTrue(engine.Worker(db).run_once())
                self.assertEqual(queue.get(db,job["id"])["error"],"encrypted_epub_unsupported")
                self.assertFalse((root/"results"/(job["id"]+".epub")).exists())


    def test_yandex_epub_mimetype_normalization(self):
        import zipfile
        from server import engine
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            container='<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="book.opf" media-type="application/oebps-package+xml"/></rootfiles></container>'
            package='<package xmlns="http://www.idpf.org/2007/opf"><metadata/><manifest><item id="chapter" href="chapter.xhtml" media-type="application/xhtml+xml"/></manifest><spine><itemref idref="chapter"/></spine></package>'
            files={"META-INF/container.xml":container,"book.opf":package,"chapter.xhtml":"<html>Test</html>"}
            for index,mime in enumerate((None,"application/epub+zip\n")):
                path=root/f"repair-{index}.epub"
                with zipfile.ZipFile(path,"w") as z:
                    for name,data in files.items():
                        z.writestr(name,data)
                    if mime is not None:
                        z.writestr("mimetype",mime)
                self.assertTrue(engine.normalize_epub(path,lambda:None))
                with zipfile.ZipFile(path) as z:
                    self.assertEqual(z.namelist()[0],"mimetype")
                    self.assertEqual(z.getinfo("mimetype").compress_type,zipfile.ZIP_STORED)
                    self.assertEqual(z.read("mimetype"),b"application/epub+zip")
                    for name,data in files.items():
                        self.assertEqual(z.read(name),data.encode())
                self.assertFalse(engine.normalize_epub(path,lambda:None))
            for index,(extra,code) in enumerate((
                ({"mimetype":"application/zip"},"epub_wrong_mimetype"),
                ({"META-INF/encryption.xml":"<encryption/>"},"encrypted_epub_unsupported"),
                ({"META-INF/rights.xml":"<rights/>"},"encrypted_epub_unsupported"),
                ({"book.opf":"<not-package/>"},"epub_invalid_package"),
            )):
                path=root/f"reject-{index}.epub"
                with zipfile.ZipFile(path,"w") as z:
                    for name,data in {**files,**extra}.items():
                        z.writestr(name,data)
                original=path.read_bytes()
                with self.assertRaisesRegex(engine.ProviderError,code):
                    engine.normalize_epub(path,lambda:None)
                self.assertEqual(path.read_bytes(),original)


    def test_prepare_epub_repairs_cover_and_tags(self):
        import io,zipfile
        from PIL import Image
        from server import prepare_epub, metadata, covers
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"sample.epub"
            buf=io.BytesIO()
            Image.new("RGB",(100,150),"blue").save(buf,format="JPEG")
            jpeg=buf.getvalue()
            container='<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>'
            opf='<package xmlns="http://www.idpf.org/2007/opf" xmlns:dc="http://purl.org/dc/elements/1.1/" version="2.0"><metadata><dc:identifier>id</dc:identifier><dc:title>Old</dc:title><dc:creator>Author</dc:creator><dc:rights>Original rights</dc:rights><meta name="cover" content="cover_image"/></metadata><manifest><item id="cover_image" href="cover.jpg" media-type="image/jpeg"/><item id="first" href="first.html" media-type="application/xhtml+xml"/><item id="actual" href="actual.jpeg" media-type="image/jpeg"/></manifest><spine><itemref idref="first"/></spine><guide><reference href="cover.jpg" type="cover"/></guide></package>'
            page=b'<html><head><link href="book.css"></head><body><img src="actual.jpeg"></body></html>'
            original={"META-INF/container.xml":container.encode(),"OEBPS/content.opf":opf.encode(),"OEBPS/cover.jpg":b"x","OEBPS/first.html":page,"OEBPS/actual.jpeg":jpeg,"extra.json":b"{}"}
            with zipfile.ZipFile(path,"w") as z:
                z.writestr("mimetype","application/epub+zip")
                for name,data in original.items():
                    z.writestr(name,data)
            details={"title":"New title","authors":["Author","Coauthor"],"annotation":"Description","genres":["Science fiction"],"publishers":["Publisher"],"language":"ru","series_list":[{"title":"Series","position_label":"2"}]}
            prepare_epub.prepare(path,details,"https://books.yandex.ru/books/sample123")
            self.assertEqual(metadata.read_epub(path),{"book_title":"New title","authors":"Author, Coauthor","series":"Series","series_index":"2"})
            self.assertIsNotNone(covers.extract(path))
            with zipfile.ZipFile(path) as z:
                self.assertEqual(z.testzip(),None)
                self.assertEqual(z.read("OEBPS/cover.jpg"),jpeg)
                self.assertEqual(z.read("OEBPS/first.html"),page)
                self.assertEqual(z.read("OEBPS/actual.jpeg"),jpeg)
                self.assertEqual(z.read("extra.json"),b"{}")
                md=metadata.xml(z,"OEBPS/content.opf").find(metadata.OPF+"metadata")
                self.assertEqual(md.findtext(metadata.DC+"rights"),"Original rights")
                self.assertEqual(md.findtext(metadata.DC+"identifier"),"id")
                self.assertEqual(md.findtext(metadata.DC+"subject"),"Science fiction")
            # Reject a damaged cover when the first page contains body text.
            with zipfile.ZipFile(path,"w") as z:
                z.writestr("mimetype","application/epub+zip")
                for name,data in original.items():
                    z.writestr(name,b'<html><body>Chapter text<img src="actual.jpeg"></body></html>' if name.endswith("first.html") else data)
            before=path.read_bytes()
            with self.assertRaisesRegex(prepare_epub.PreparationError,"epub_cover_unreadable"):
                prepare_epub.prepare(path,details,"https://books.yandex.ru/books/sample123")
            self.assertEqual(path.read_bytes(),before)


    def test_cbz_preparation_and_source_format(self):
        import io,zipfile
        from PIL import Image
        from server import prepare_cbz,metadata,yandex,engine
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"sample.cbz"
            buf=io.BytesIO()
            Image.new("RGB",(100,150),"red").save(buf,format="JPEG")
            raw=buf.getvalue()
            with zipfile.ZipFile(p,"w") as z:
                z.writestr("10.jpg",raw)
                z.writestr("2.jpg",raw)
            url="https://books.yandex.ru/comicbooks/sample123"
            prepare_cbz.prepare(p,{"title":"Comic","authors":["Author"],"series_list":[{"title":"Series","position_label":"2"}]},url)
            with zipfile.ZipFile(p) as z:
                self.assertEqual(prepare_cbz.pages(z),["2.jpg","10.jpg"])
                self.assertEqual(z.read("2.jpg"),raw)
                self.assertEqual(z.read("10.jpg"),raw)
                self.assertEqual(z.testzip(),None)
            self.assertEqual(metadata.read_cbz(p),{"book_title":"Comic","authors":"Author","series":"Series","series_index":"2"})
            self.assertIsNotNone(prepare_cbz.thumbnail(p))
            self.assertEqual(yandex.source_format(url),"cbz")
            self.assertEqual(yandex.source_format("https://books.yandex.ru/books/sample123"),"epub")
            bad=Path(tmp)/"bad.cbz"
            with zipfile.ZipFile(bad,"w") as z:
                z.writestr("1.jpg",b"x")
            with self.assertRaisesRegex(engine.ProviderError,"invalid_cbz"):
                prepare_cbz.prepare(bad,{},url)
            with TestClient(create_app(Path(tmp))) as client:
                set_password(Path(tmp)/"yabooks.sqlite3",PASSWORD)
                client.post("/api/v1/auth/login",json={"username":"admin","password":PASSWORD})
                payload={"source_url":url,"format":"cbz","provider":"yandex","export_authorized":True}
                with patch.object(yandex,"enabled",return_value=True),patch.object(yandex,"configured",return_value=True):
                    self.assertEqual(client.post("/api/v1/downloads",json={**payload,"format":"epub"}).status_code,422)
                    self.assertEqual(client.post("/api/v1/downloads",json={**payload,"export_authorized":False}).status_code,422)
                    self.assertEqual(client.post("/api/v1/downloads",json=payload).status_code,201)


    def test_audio_render_formats_and_metadata(self):
        import io,zipfile,json
        from PIL import Image
        from server import prepare_audio as audio,metadata,yandex
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            chapters=[]
            for n in (1,2):
                p=root/f"source-{n}.m4a"
                audio.run(["ffmpeg","-nostdin","-v","error","-f","lavfi","-i","sine=frequency=440:duration=1.2","-c:a","aac",str(p)])
                chapters.append((n,f"Chapter {n}",p))
            cover=io.BytesIO()
            Image.new("RGB",(80,120),"red").save(cover,format="JPEG")
            url="https://books.yandex.ru/audiobooks/sample123"
            details={"title":"Audio book","authors":["Author"],"narrators":["Reader"],"series_list":[{"title":"Series","position_label":"2"}]}
            for mode in audio.FORMATS:
                target=root/(mode+"."+metadata.artifact_suffix(mode))
                audio.render(chapters,details,url,mode,target,cover.getvalue())
                audio.validate(target,mode,lambda:None)
                tags=audio.read_tags(target,mode)
                self.assertEqual(tags["book_title"],"Audio book")
                self.assertEqual(tags["authors"],"Author")
                if mode!="m4b":
                    with zipfile.ZipFile(target) as z:
                        self.assertEqual(z.namelist(),["01."+mode,"02."+mode,"cover.jpg","metadata.json"])
                        self.assertEqual(json.loads(z.read("metadata.json"))["narrator"],"Reader")
                        self.assertEqual(z.testzip(),None)
                else:
                    self.assertEqual(len(audio.probe(target)[2]["chapters"]),2)
            self.assertTrue(yandex.accepts_format(url,"m4a"))
            self.assertFalse(yandex.accepts_format(url,"epub"))
            self.assertEqual(metadata.attachment_name({"format":"mp3","title":"Book","id":"x"}),"Book.zip")
            with self.assertRaisesRegex(audio.AudioError,"audio_incomplete"):
                audio.render([chapters[0],chapters[0]],details,url,"m4a",root/"bad.zip")

    def test_audio_offline_chapter_selection(self):
        from server import yandex
        base="https://audio.bookmate.ru/"
        def track(number,maximum=None,minimum=None,**extra):
            return {"number":number,"offline":{"max_bit_rate":{"url":maximum},"min_bit_rate":{"url":minimum}},**extra}
        playlist={"tracks":[track(2,minimum=base+"two.m3u8?sig=x"),track(1,base+"one.m3u8?sig=.m3u8",base+"low.m3u8")]}
        self.assertEqual(yandex.playlist_files(playlist,500),[(1,"",base+"one.m4a?sig=.m3u8"),(2,"",base+"two.m4a?sig=x")])
        self.assertEqual(yandex.playlist_files({"tracks":[track(1,"https://cdn.example.invalid/audio.m3u8")]},500),[(1,"","https://cdn.example.invalid/audio.m4a")])
        for entry,code in [(track(1,base+"one.m3u8",drm=True),"audio_access_denied"),
                           (track(1,base+"one.m3u8",download={"allowed":False}),"audio_access_denied"),
                           (track(1,"http://example.invalid/audio.m3u8"),"audio_file_origin_unsupported"),
                           (track(2,base+"two.m3u8"),"audio_incomplete"),
                           (track(1),"audio_offline_unavailable")]:
            with self.assertRaisesRegex(yandex.AdapterError,code):
                yandex.playlist_files({"tracks":[entry]},500)

    def test_audio_offline_export_pipeline(self):
        import asyncio
        from unittest.mock import Mock,AsyncMock,patch
        from server import yandex,prepare_audio
        url="https://books.yandex.ru/audiobooks/sample123"
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            target=root/"book.zip"
            client=Mock()
            client.client.headers={"auth-token":"synthetic"}
            client.api_get=AsyncMock(return_value={"tracks":[{"number":1,"title":"Chapter","offline":{"max_bit_rate":{"url":"https://audio.bookmate.ru/chapter.m3u8?sig=x"}}}]})
            calls=[]
            def fetch(link,path,token,limit,on_bytes=None,**kwargs):
                calls.append(link)
                if on_bytes:
                    on_bytes(9,9)
                path.write_bytes(b"synthetic")
                return 9
            with patch.object(yandex,"fetch_audio_file",side_effect=fetch),patch.object(prepare_audio,"render") as render:
                self.assertEqual(asyncio.run(yandex.export_audio(client,{"audiobook":{"can_be_read":True}},{"title":"Test"},url,target,"m4a",prepare_audio)),0)
                self.assertEqual(calls,["https://audio.bookmate.ru/chapter.m4a?sig=x"])
                render.assert_called_once()
                client.api_get.reset_mock()
                self.assertEqual(asyncio.run(yandex.export_audio(client,{"audiobook":{"can_be_read":False}}, {},url,target,"m4a",prepare_audio)),31)
                client.api_get.assert_not_called()

    def test_partial_audio_range_resume_and_safe_fallback(self):
        from unittest.mock import Mock,patch
        from server import yandex,engine,resume_cache
        import hashlib
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            link="https://audio.bookmate.ru/chapter.m4a"
            key="a"*64
            path=root/"1.m4a.part"
            tag='"version-one"'
            def response(status,headers,chunks):
                obj=Mock()
                obj.status=status
                obj.getheader.side_effect=lambda k,d=None:headers.get(k,d)
                obj.read1.side_effect=chunks
                obj.__enter__=Mock(return_value=obj)
                obj.__exit__=Mock(return_value=False)
                conn=Mock()
                conn.getresponse.return_value=obj
                return conn
            def interrupted():
                resume_cache.discard_partial(path)
                first=response(200,{"Content-Length":"8","ETag":tag},[b"abcd",b""])
                with patch.object(engine,"PinnedHTTPS",return_value=first):
                    with self.assertRaisesRegex(yandex.AdapterError,"audio_file_incomplete"):
                        yandex.fetch_audio_file(link,path,"synthetic",100,resume_key=key)
                self.assertEqual(resume_cache.read_record(resume_cache.partial_record(path))["size"],4)
            interrupted()
            # Simulate uncheckpointed bytes written before a process crash.
            with path.open("ab") as f:
                f.write(b"xx")
            second=response(206,{"Content-Length":"4","Content-Range":"bytes 4-7/8","ETag":tag},[b"efgh",b""])
            with patch.object(engine,"PinnedHTTPS",return_value=second):
                self.assertEqual(yandex.fetch_audio_file(link,path,"synthetic",100,resume_key=key),8)
            self.assertEqual(second.request.call_args.kwargs["headers"]["Range"],"bytes=4-")
            self.assertEqual(second.request.call_args.kwargs["headers"]["If-Range"],tag)
            self.assertEqual(path.read_bytes(),b"abcdefgh")
            interrupted()
            full=response(200,{"Content-Length":"8","ETag":'"new"'},[b"12345678",b""])
            with patch.object(engine,"PinnedHTTPS",return_value=full):
                self.assertEqual(yandex.fetch_audio_file(link,path,"synthetic",100,resume_key=key),8)
            self.assertEqual(path.read_bytes(),b"12345678")
            interrupted()
            bad=response(206,{"Content-Length":"4","Content-Range":"bytes 3-6/8","ETag":tag},[b"bad",b""])
            full=response(200,{"Content-Length":"8","ETag":tag},[b"abcdefgh",b""])
            with patch.object(engine,"PinnedHTTPS",side_effect=[bad,full]):
                self.assertEqual(yandex.fetch_audio_file(link,path,"synthetic",100,resume_key=key),8)
            self.assertNotIn("Range",full.request.call_args.kwargs["headers"])
            interrupted()
            path.write_bytes(b"xxxx")
            full=response(200,{"Content-Length":"8"},[b"abcdefgh",b""])
            with patch.object(engine,"PinnedHTTPS",return_value=full):
                self.assertEqual(yandex.fetch_audio_file(link,path,"synthetic",100,resume_key=key),8)
            self.assertNotIn("Range",full.request.call_args.kwargs["headers"])
            self.assertFalse(resume_cache.partial_record(path).exists())
            self.assertFalse(resume_cache.strong_etag('W/"weak"'))

    def test_audio_media_headers_and_redirect(self):
        from unittest.mock import Mock,patch
        from server import yandex,engine
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            def response(status,headers,body=b""):
                obj=Mock()
                obj.status=status
                obj.getheader.side_effect=lambda k,d=None:headers.get(k,d)
                obj.read1.side_effect=[body,b""]
                obj.__enter__=Mock(return_value=obj)
                obj.__exit__=Mock(return_value=False)
                return obj
            first,second=Mock(),Mock()
            first.getresponse.return_value=response(302,{"Location":"https://audio.bookmate.ru/chapter.m4a?sig=x"})
            second.getresponse.return_value=response(200,{"Content-Length":"4"},b"test")
            with patch.object(engine,"PinnedHTTPS",side_effect=[first,second]):
                self.assertEqual(yandex.fetch_audio_file("https://api.bookmate.yandex.net/chapter.m4a",root/"audio","synthetic",100),4)
            self.assertEqual(first.request.call_args.kwargs["headers"]["auth-token"],"synthetic")
            self.assertNotIn("auth-token",second.request.call_args.kwargs["headers"])
            self.assertEqual((root/"audio").read_bytes(),b"test")


    def test_audio_access_diagnostics(self):
        import httpx
        from server import yandex
        from unittest.mock import patch
        url="https://books.yandex.ru/audiobooks/sample123"
        cases=[
            ({}, "audio_availability_unknown"),
            ({"can_be_read":False,"export":{"allowed":True,"chapters":[{}]}}, "audio_access_denied"),
            ({"can_be_listened":False}, "audio_access_denied"),
            ({"can_be_listened":True}, "audio_playlist_required"),
            ({"can_be_read":True}, "audio_playlist_required"),
            ({"export":{"allowed":True,"chapters":[]}}, "audio_incomplete"),
            ({"export":{"allowed":True,"chapters":[{"url":"https://example.invalid/private"}]}}, "ready"),
        ]
        with patch.object(yandex,"enabled",return_value=True),patch.object(yandex,"read_token",return_value="synthetic"):
            for book,expected in cases:
                self.assertEqual(yandex.audio_export_status(book),expected)
                result=yandex.inspect_book(url,httpx.MockTransport(lambda req:httpx.Response(200,json={"audiobook":{"title":"Audio",**book}})))
                self.assertEqual(result["audio_export_status"],expected)
                self.assertNotIn("example.invalid",str(result))
                self.assertNotIn("synthetic",str(result))
            for code,expected in [(401,"yandex_auth_required"),(403,"yandex_forbidden"),(404,"yandex_book_not_found")]:
                with self.assertRaisesRegex(yandex.AdapterError,expected):
                    yandex.inspect_book(url,httpx.MockTransport(lambda req:httpx.Response(code)))


    def test_audio_media_public_address_required(self):
        import socket
        from unittest.mock import patch,Mock
        from server import yandex,engine
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for ip in ("127.0.0.1","192.168.13.10","169.254.169.254","10.0.0.1","224.0.0.1"):
                with patch.object(engine.socket,"getaddrinfo",return_value=[(socket.AF_INET,socket.SOCK_STREAM,6,"",(ip,443))]),patch.object(engine.socket,"socket") as sock:
                    with self.assertRaisesRegex(engine.ProviderError,"non_public_address"):
                        engine.PinnedHTTPS("cdn.example.invalid",timeout=1).connect()
                    sock.assert_not_called()
            for url in ("http://cdn.example.invalid/a.m4a","https://user:pass@cdn.example.invalid/a.m4a","https://cdn.example.invalid:8443/a.m4a"):
                with self.assertRaisesRegex(yandex.AdapterError,"audio_file_origin_unsupported"):
                    yandex.media_reference(url)
            conn=Mock()
            conn.request.side_effect=engine.ProviderError("non_public_address")
            with patch.object(engine,"PinnedHTTPS",return_value=conn):
                with self.assertRaisesRegex(yandex.AdapterError,"non_public_address"):
                    yandex.fetch_audio_file("https://cdn.example.invalid/chapter.m4a",root/"blocked","secret",100)
            self.assertFalse((root/"blocked").exists())
            self.assertNotIn("auth-token",conn.request.call_args.kwargs["headers"])


    def test_live_progress_snapshots_and_queue_counts(self):
        from server import progress,queue
        from server.app import initialize
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            db=root/"yabooks.sqlite3"
            initialize(db)
            job=queue.create(db,"https://example.org/a","Book","epub","direct")
            queue.claim(db)
            part=root/"results"/(job["id"]+".part")
            progress.begin(part)
            try:
                reporter=progress.Reporter(root/"progress.json")
                reporter("downloading",chapters_done=2,chapters_total=138,chapter=3,file_bytes=100,file_total=200,bytes_done=500,rate=50,url="secret")
                event=progress.read_event(root/"progress.json")
                self.assertEqual(event["chapters_done"],2)
                self.assertNotIn("url",event)
                progress.update(part,event)
                view=queue.list_jobs(db,None,25,0,"active")
                self.assertEqual({k:v for k,v in view["items"][0]["progress"].items() if k in event},event)
                self.assertIn("stage_elapsed_seconds",view["items"][0]["progress"])
                self.assertEqual(view["counts"]["running"],1)
                reporter("processing",chapters_done=4,chapters_total=138)
                progress.update(part,progress.read_event(root/"progress.json"))
                self.assertEqual(queue.list_jobs(db,None,25,0)["items"][0]["progress"]["stage"],"processing")
                queue.finish(db,job["id"],"completed",123)
                history=queue.list_jobs(db,None,25,0,"history")
                self.assertNotIn("progress",history["items"][0])
                self.assertEqual(history["counts"]["completed"],1)
            finally:
                progress.end(part)

    def test_audio_render_reports_processing_and_packaging(self):
        from unittest.mock import Mock,patch
        from server import prepare_audio
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            source=root/"source.m4a"
            source.write_bytes(b"test")
            target=root/"output.zip"
            report=Mock()
            def fake_run(args,*a,**kw):
                Path(args[-1]).write_bytes(b"test")
            with patch.object(prepare_audio,"probe",return_value=({"codec_name":"aac"},1.0,{})),patch.object(prepare_audio,"run",side_effect=fake_run):
                prepare_audio.render([(1,"Chapter",source)],{"title":"Test"},"https://example.org","m4a",target,report=report)
            self.assertEqual(report.call_args_list[0].args,("processing",))
            self.assertEqual(report.call_args_list[0].kwargs["chapters_done"],0)
            self.assertEqual(report.call_args_list[-1].args,("packaging",))
            self.assertEqual(report.call_args_list[-1].kwargs["chapters_done"],1)


    def test_quality_settings_and_batch_persistence(self):
        from server import queue,yandex
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            db=root/"yabooks.sqlite3"
            with TestClient(create_app(root)) as client:
                set_password(db,PASSWORD)
                client.post("/api/v1/auth/login",json={"username":"admin","password":PASSWORD})
                data={"source_url":"https://books.yandex.ru/audiobooks/sample123","title":"Sample","format":"m4a","provider":"yandex","export_authorized":True,"audio_quality":"min","audio_bitrate":96}
                with patch.object(yandex,"enabled",return_value=True),patch.object(yandex,"configured",return_value=True):
                    self.assertEqual(client.post("/api/v1/downloads",json={**data,"audio_bitrate":101}).status_code,422)
                    response=client.post("/api/v1/yandex/batch",json=[data,{**data,"source_url":"https://books.yandex.ru/audiobooks/sample456"}])
                    self.assertEqual(response.status_code,201)
                    self.assertEqual(response.json()["added"],2)
                    view=queue.list_jobs(db,None,25,0)
                    self.assertEqual(view["items"][0]["audio_quality"],"min")
                    self.assertEqual(view["items"][0]["audio_bitrate"],96)
                    self.assertEqual(view["batches"][response.json()["batch_id"]]["queued"],2)
                    self.assertEqual(client.post("/api/v1/yandex/batch",json=[data]).json()["skipped"],1)

    def test_collection_metadata_and_quality_selection(self):
        import httpx
        from unittest.mock import patch
        from server import yandex
        data={"parts":[{"resource_type":"audiobook","resource":{"uuid":"sample123","title":"Audio"},"position_label":"2"},{"resource_type":"book","resource":{"uuid":"sample456","title":"Book"}}]}
        with patch.object(yandex,"enabled",return_value=True),patch.object(yandex,"read_token",return_value="synthetic"):
            result=yandex.inspect_collection("https://books.yandex.ru/series/sample123",httpx.MockTransport(lambda r:httpx.Response(200,json=data)))
        self.assertEqual([x["format"] for x in result["items"]],["audio","epub"])
        self.assertEqual(result["items"][0]["position"],"2")
        tracks={"tracks":[{"number":1,"offline":{"max_bit_rate":{"url":"https://example.org/high.m4a"},"min_bit_rate":{"url":"https://example.org/low.m4a"}}}]}
        self.assertEqual(yandex.playlist_files(tracks,500,"min")[0][2],"https://example.org/low.m4a")
        self.assertEqual(yandex.playlist_files(tracks,500,"max")[0][2],"https://example.org/high.m4a")

    def test_audio_explicit_bitrate_arguments(self):
        from unittest.mock import patch
        from server import prepare_audio
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            src=root/"source.m4a"
            src.write_bytes(b"test")
            cmds=[]
            def run(args,*a,**kw):
                cmds.append(args)
                Path(args[-1]).write_bytes(b"test")
            with patch.object(prepare_audio,"probe",return_value=({"codec_name":"aac"},1.0,{})),patch.object(prepare_audio,"run",side_effect=run):
                prepare_audio.render([(1,"Chapter",src)],{"title":"Test"},"https://example.org","m4a",root/"test.zip",bitrate=96)
            self.assertIn("96k",cmds[0])
            self.assertIn("aac",cmds[0])
            self.assertNotIn("copy",cmds[0])


    def test_vbr_quality_arguments(self):
        from server import prepare_audio as audio
        for level,(mp3,aac) in audio.VBR_QUALITY.items():
            for mode in audio.FORMATS:
                args=audio.encoding_args(mode,"mp3" if mode=="mp3" else "aac",vbr=level)
                self.assertEqual(args[args.index("-q:a")+1],mp3 if mode=="mp3" else aac)
                self.assertNotIn("-b:a",args)
                self.assertNotIn("copy",args)
        self.assertIn("copy",audio.encoding_args("m4a","aac"))
        self.assertIn("96k",audio.encoding_args("mp3","mp3",96))
        with self.assertRaises(audio.AudioError):
            audio.encoding_args("mp3","mp3",96,"high")

    def test_vbr_real_audio_formats(self):
        import zipfile
        from server import prepare_audio as audio,metadata
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            chapters=[]
            for n in (1,2):
                path=root/f"source-{n}.m4a"
                audio.run(["ffmpeg","-nostdin","-v","error","-f","lavfi","-i","sine=frequency=440:duration=1.2","-c:a","aac",str(path)])
                chapters.append((n,f"Chapter {n}",path))
            for mode in audio.FORMATS:
                target=root/(mode+"."+metadata.artifact_suffix(mode))
                audio.render(chapters,{"title":"Test"},"https://example.org",mode,target,vbr="balanced")
                audio.validate(target,mode,lambda:None)
                if mode=="m4b":
                    self.assertEqual(len(audio.probe(target)[2]["chapters"]),2)
                else:
                    with zipfile.ZipFile(target) as z:
                        for n in (1,2):
                            path=root/f"check-{n}.{mode}"
                            path.write_bytes(z.read(f"{n:02}.{mode}"))
                            self.assertEqual(audio.probe(path)[0]["codec_name"],"mp3" if mode=="mp3" else "aac")

    def test_vbr_job_settings_migrate_and_validate(self):
        from server import queue
        from server.app import initialize,NewJob,SCHEMA_VERSION
        from pydantic import ValidationError
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/"yabooks.sqlite3"
            initialize(db)
            old=queue.create(db,"https://example.org/old","Old","m4a","pending",audio_bitrate=96)
            with sqlite3.connect(db) as conn:
                conn.execute("ALTER TABLE jobs DROP COLUMN audio_vbr")
                conn.execute("PRAGMA user_version=7")
            initialize(db)
            self.assertEqual(SCHEMA_VERSION,14)
            self.assertEqual(queue.get(db,old["id"])["audio_bitrate"],96)
            self.assertEqual(queue.get(db,old["id"])["audio_vbr"],"off")
            data={"source_url":"https://books.yandex.ru/audiobooks/sample123","format":"m4a","provider":"yandex","audio_vbr":"high"}
            job=NewJob(**data)
            saved=queue.create(db,job.source_url,"Test",job.format,job.provider,audio_vbr=job.audio_vbr)
            self.assertEqual(queue.get(db,saved["id"])["audio_vbr"],"high")
            with self.assertRaises(ValidationError):
                NewJob(**data,audio_bitrate=96)
            with self.assertRaises(ValidationError):
                NewJob(**{**data,"format":"epub"})


    def test_audio_assets_info_and_cover(self):
        import io
        from PIL import Image
        from server import prepare_audio as audio,audio_assets,covers
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            source=root/"source.m4a"
            audio.run(["ffmpeg","-nostdin","-v","error","-f","lavfi","-i","sine=frequency=440:duration=1.2","-c:a","aac",str(source)])
            jpg=io.BytesIO()
            Image.new("RGB",(80,120),"red").save(jpg,format="JPEG")
            for mode in ("m4a","m4b"):
                target=root/("original.m4b" if mode=="m4b" else "original.zip")
                audio.render([(1,"Chapter",source)],{"title":"Test","authors":["Author"]},"https://example.org",mode,target,jpg.getvalue())
                self.assertIsNotNone(covers.cached(target,root/"covers"))
                info=audio_assets.inspect(target,mode)
                self.assertEqual(info["chapters"],1)
                self.assertEqual(info["codecs"],["aac"])
                self.assertGreater(info["average_kbps"],0)


    def test_local_audio_conversion_preserves_source(self):
        import hashlib
        from server import prepare_audio as audio,audio_assets
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            src=root/"source.m4a"
            audio.run(["ffmpeg","-nostdin","-v","error","-f","lavfi","-i","sine=frequency=440:duration=1.2","-c:a","aac",str(src)])
            original=root/"original.zip"
            audio.render([(1,"Chapter",src)],{"title":"Test","authors":["Author"]},"https://example.org","m4a",original)
            digest=hashlib.sha256(original.read_bytes()).digest()
            target=root/"converted.zip"
            audio_assets.convert(original,"m4a",target,"mp3",0,"balanced")
            self.assertEqual(audio_assets.inspect(target,"mp3")["codecs"],["mp3"])
            self.assertEqual(audio.read_tags(target,"mp3")["book_title"],"Test")
            self.assertEqual(hashlib.sha256(original.read_bytes()).digest(),digest)

    def test_local_job_and_delete_guard(self):
        from server import queue
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            db=root/"yabooks.sqlite3"
            with patch("server.engine.Worker.start"),TestClient(create_app(root)) as client:
                set_password(db,PASSWORD)
                client.post("/api/v1/auth/login",json={"username":"admin","password":PASSWORD})
                job=queue.create(db,"https://example.org/audio","Test","m4a","direct")
                queue.claim(db)
                queue.finish(db,job["id"],"completed",4)
                (root/"results").mkdir()
                path=root/"results"/(job["id"]+".zip")
                path.write_bytes(b"test")
                url="/api/v1/downloads/"+job["id"]
                response=client.post(url+"/audio-convert",json={"format":"mp3","audio_vbr":"balanced"})
                self.assertEqual(response.status_code,201)
                new=response.json()
                self.assertEqual(new["source_job_id"],job["id"])
                from server import storage,resume_cache,progress
                claimed=queue.claim(db,(),include_local=True)
                part=storage.work_file(db,claimed)
                cache_root,_=resume_cache.prepare(part)
                rendered=resume_cache.Cache(resume_cache.private_dir(cache_root/"rendered",True))
                rendered.record_total(2)
                temp=rendered.begin(1,".mp3")
                temp.write_bytes(b"saved")
                rendered.commit(1,".mp3","a"*64,temp,5)
                queue.transition(db,new["id"],"pause")
                queue.recover(db)
                saved=progress.attach(db,queue.get(db,new["id"]))["progress"]
                self.assertEqual(saved,{"stage":"processing","chapters_done":1,"chapters_total":2,"bytes_done":5,"saved_only":True})
                queue.transition(db,new["id"],"resume")
                self.assertEqual(queue.claim(db,(),include_local=True)["work_dir"],claimed["work_dir"])
                queue.transition(db,new["id"],"pause")
                self.assertEqual(client.post(url+"/remove",json={"confirm":True}).status_code,409)
                self.assertTrue(path.exists())
                queue.transition(db,new["id"],"cancel")
                self.assertFalse(cache_root.exists())
                self.assertEqual(client.post(url+"/remove",json={"confirm":False}).status_code,422)
                self.assertEqual(client.post(url+"/remove",json={"confirm":True},headers={"sec-fetch-site":"cross-site"}).status_code,403)
                self.assertEqual(client.post(url+"/remove",json={"confirm":True}).status_code,200)
                self.assertFalse(path.exists())
                self.assertEqual(client.get(url).status_code,404)


    def test_audio_profiles_persist(self):
        from server import profiles
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            db=root/"yabooks.sqlite3"
            with TestClient(create_app(root)) as client:
                self.assertEqual(client.get("/api/v1/settings/audio-profiles").status_code,401)
                set_password(db,PASSWORD)
                client.post("/api/v1/auth/login",json={"username":"admin","password":PASSWORD})
                items=client.get("/api/v1/settings/audio-profiles").json()["items"]
                self.assertEqual(len(items),3)
                self.assertEqual(client.post("/api/v1/settings/audio-profiles",json={"items":[{**items[1],"audio_bitrate":96}]}).status_code,422)
                self.assertEqual(client.post("/api/v1/settings/audio-profiles",json={"items":items[:1]},headers={"sec-fetch-site":"cross-site"}).status_code,403)
                self.assertEqual(client.post("/api/v1/settings/audio-profiles",json={"items":items[:1]}).status_code,200)
                self.assertEqual(len(profiles.load_audio(db).items),1)


    def test_ui_navigation_and_separate_queue(self):
        from server.dashboard import DASHBOARD
        from html.parser import HTMLParser
        class IDs(HTMLParser):
            def __init__(self):
                super().__init__()
                self.ids=[]
            def handle_starttag(self,tag,attrs):
                self.ids.extend(v for k,v in attrs if k=="id")
        parser=IDs()
        parser.feed(DASHBOARD)
        self.assertEqual(len(parser.ids),len(set(parser.ids)))
        html=DASHBOARD.split("<script>")[0]
        self.assertIn("Добавить книги",html)
        self.assertIn("Все",html)
        self.assertLess(html.index('id="directadd"'),html.index('id="tab-downloads"'))
        self.assertGreater(html.index('id="yandexconnection"'),html.index('id="tab-settings"'))
        self.assertIn('id="jobempty"',html)


    def test_audio_profile_default_and_legacy_settings(self):
        from server import profiles
        from pydantic import ValidationError
        from server.app import initialize
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/"yabooks.sqlite3"
            initialize(db)
            fresh=profiles.load_audio(db)
            self.assertEqual(fresh.default_id,"original")
            legacy={"items":[{"id":"my","name":"My profile","format":"mp3","audio_vbr":"high"}]}
            import json
            with sqlite3.connect(db) as conn:
                conn.execute("INSERT OR REPLACE INTO metadata VALUES (?,?)",("audio_profiles",json.dumps(legacy)))
            restored=profiles.load_audio(db)
            self.assertIsNone(restored.default_id)
            self.assertEqual(restored.items[0].audio_vbr,"high")
            with self.assertRaises(ValidationError):
                profiles.AudioSettings.model_validate({**legacy,"default_id":"missing"})
            settings=profiles.AudioSettings.model_validate({**legacy,"default_id":"my"})
            profiles.save_audio(db,settings)
            self.assertEqual(profiles.load_audio(db).default_id,"my")
            self.assertEqual(profiles.load_audio(db).items[0].format,"mp3")

    def test_audio_profile_settings_ui_location(self):
        from server.dashboard import DASHBOARD
        html=DASHBOARD.split("<script>")[0]
        self.assertLess(html.index('id="audiopreset"'),html.index('id="tab-settings"'))
        self.assertGreater(html.index('id="audioprofilelist"'),html.index('id="tab-settings"'))
        self.assertGreater(html.index('id="defaultaudioprofile"'),html.index('id="tab-settings"'))
        self.assertNotIn('id="saveaudiopreset"',html)


    def test_compact_settings_editors(self):
        from server.dashboard import DASHBOARD
        for start,end in (("function renderProfileEditor(","$('defaultprofile').onchange"),
                          ("function renderSettings(","$('savecatalogs').onclick")):
            editor=DASHBOARD.split(start,1)[1].split(end,1)[0]
            self.assertIn("document.createElement('details')",editor)
            self.assertIn("document.createElement('summary')",editor)
            self.assertIn("box.open=",editor)
            self.assertIn("updateSummary",editor)
        self.assertIn("renderProfileEditor('custom-'+i)",DASHBOARD)
        self.assertIn("renderSettings(item)",DASHBOARD)


    def test_oauth_device_flow_session_and_token_storage(self):
        from unittest.mock import patch
        from server import yandex,yandex_oauth
        with tempfile.TemporaryDirectory() as tmp:
            tokenfile=Path(tmp)/"secrets"/"yandex"/"token.txt"
            reply={"device_code":"synthetic-device-secret","user_code":"ABC123","verification_url":"https://oauth.yandex.ru/device","expires_in":300,"interval":5}
            flow=yandex_oauth.DeviceFlow()
            with patch.dict("os.environ",{"YABOOKS_OAUTH_CLIENT_ID":"test-client","YABOOKS_OAUTH_CLIENT_SECRET":"test-secret","YABOOKS_YANDEX_ENABLED":"1"}),patch.object(yandex,"TOKEN",tokenfile),patch.object(yandex_oauth,"post",side_effect=[reply,{"error":"authorization_pending"},{"access_token":"synthetic-access-secret","token_type":"bearer"}]) as post,patch.object(yandex_oauth.time,"monotonic",return_value=100) as clock:
                view=flow.start("session-a")
                self.assertEqual(view["user_code"],"ABC123")
                self.assertNotIn("device_code",view)
                self.assertEqual(flow.poll("session-a")["status"],"pending")
                with self.assertRaisesRegex(yandex.AdapterError,"oauth_no_attempt"):
                    flow.poll("session-b")
                self.assertEqual(post.call_count,1)
                clock.return_value=106
                self.assertEqual(flow.poll("session-a")["status"],"pending")
                clock.return_value=112
                self.assertEqual(flow.poll("session-a"),{"status":"completed"})
                self.assertEqual(yandex.read_token(),"synthetic-access-secret")
                self.assertEqual(tokenfile.stat().st_mode & 0o777,0o600)
                with self.assertRaisesRegex(yandex.AdapterError,"oauth_no_attempt"):
                    flow.poll("session-a")

    def test_oauth_api_requires_local_session_and_json(self):
        from unittest.mock import patch
        from server import yandex_oauth
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            with TestClient(create_app(root)) as client:
                url="/api/v1/yandex/oauth/"
                self.assertEqual(client.post(url+"start",json={}).status_code,401)
                set_password(root/"yabooks.sqlite3",PASSWORD)
                client.post("/api/v1/auth/login",json={"username":"admin","password":PASSWORD})
                with patch.object(yandex_oauth,"available",return_value=False):
                    self.assertEqual(client.get(url+"status").json(),{"available":False})
                    self.assertEqual(client.post(url+"start",json={}).status_code,422)
                self.assertEqual(client.post(url+"start",json={},headers={"sec-fetch-site":"cross-site"}).status_code,403)
                self.assertEqual(client.post(url+"cancel",json={}).json(),{"status":"canceled"})


    def test_implicit_flow_state_and_redirect_validation(self):
        from unittest.mock import patch
        from urllib.parse import urlsplit,parse_qs,urlencode
        from server import yandex,yandex_oauth
        with tempfile.TemporaryDirectory() as tmp:
            tokenfile=Path(tmp)/"secrets"/"yandex"/"token.txt"
            flow=yandex_oauth.ImplicitFlow()
            with patch.dict("os.environ",{"YABOOKS_OAUTH_CLIENT_ID":"own-client","YABOOKS_OAUTH_CLIENT_SECRET":"","YABOOKS_YANDEX_ENABLED":"1"}),patch.object(yandex,"TOKEN",tokenfile):
                self.assertTrue(yandex_oauth.implicit_available())
                result=flow.start("local-admin")
                params=parse_qs(urlsplit(result["authorization_url"]).query)
                self.assertEqual(params["response_type"],["token"])
                self.assertEqual(params["client_id"],["own-client"])
                state=params["state"][0]
                fragment=urlencode({"access_token":"synthetic-access","state":state,"token_type":"bearer"})
                good="https://oauth.yandex.ru/verification_code#"+fragment
                for invalid in ("https://example.org/#"+fragment,"https://oauth.yandex.ru.evil.example/verification_code#"+fragment,good.replace(state,"wrong")):
                    with self.assertRaisesRegex(yandex.AdapterError,"oauth_invalid_response"):
                        flow.finish("local-admin",invalid)
                with self.assertRaisesRegex(yandex.AdapterError,"oauth_no_attempt"):
                    flow.finish("another-admin",good)
                self.assertFalse(tokenfile.exists())
                self.assertEqual(flow.finish("local-admin",good),{"status":"completed"})
                self.assertEqual(yandex.read_token(),"synthetic-access")
                with self.assertRaisesRegex(yandex.AdapterError,"oauth_no_attempt"):
                    flow.finish("local-admin",good)

    def test_implicit_flow_custom_client_and_cancel(self):
        from unittest.mock import patch
        from urllib.parse import urlsplit,parse_qs
        from server import yandex,yandex_oauth
        flow=yandex_oauth.ImplicitFlow()
        with patch.dict("os.environ",{"YABOOKS_OAUTH_CLIENT_ID":"own-client","YABOOKS_YANDEX_ENABLED":"1"}):
            result=flow.start("admin")
            params=parse_qs(urlsplit(result["authorization_url"]).query)
            self.assertEqual(params["redirect_uri"],["https://oauth.yandex.ru/verification_code"])
            flow.cancel("admin")
            with self.assertRaisesRegex(yandex.AdapterError,"oauth_no_attempt"):
                flow.finish("admin","invalid")

    def test_implicit_api_rejects_unauthenticated_and_cross_site(self):
        from unittest.mock import patch
        from server import yandex_oauth
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            with TestClient(create_app(root)) as client:
                url="/api/v1/yandex/implicit/"
                self.assertEqual(client.post(url+"start",json={}).status_code,401)
                set_password(root/"yabooks.sqlite3",PASSWORD)
                client.post("/api/v1/auth/login",json={"username":"admin","password":PASSWORD})
                self.assertEqual(client.post(url+"finish",json={"result_url":"secret"},headers={"sec-fetch-site":"cross-site"}).status_code,403)
                response=client.post(url+"finish",json={"result_url":"secret"})
                self.assertEqual(response.status_code,422)
                self.assertNotIn("secret",response.text)


    def test_callback_pkce_session_and_single_use(self):
        from unittest.mock import patch
        from urllib.parse import urlsplit,parse_qs
        from server import yandex,yandex_oauth
        import hashlib,base64
        with tempfile.TemporaryDirectory() as tmp:
            tokenfile=Path(tmp)/"secrets"/"yandex"/"token.txt"
            env={"YABOOKS_OAUTH_CLIENT_ID":"own-client","YABOOKS_OAUTH_CLIENT_SECRET":"","YABOOKS_OAUTH_CALLBACK_URL":"http://192.168.13.10:8788/oauth/yandex/callback","YABOOKS_YANDEX_ENABLED":"1"}
            with patch.dict("os.environ",env),patch.object(yandex,"TOKEN",tokenfile),patch.object(yandex_oauth,"post",return_value={"access_token":"synthetic-token","token_type":"bearer"}) as post:
                flow=yandex_oauth.CallbackFlow()
                self.assertTrue(yandex_oauth.callback_available())
                result=flow.start("admin")
                params=parse_qs(urlsplit(result["authorization_url"]).query)
                self.assertEqual(params["response_type"],["code"])
                self.assertEqual(params["code_challenge_method"],["S256"])
                state=params["state"][0]
                data={"state":state,"code":"synthetic-code"}
                with self.assertRaisesRegex(yandex.AdapterError,"oauth_no_attempt"):
                    flow.finish("other",data)
                with self.assertRaisesRegex(yandex.AdapterError,"oauth_invalid_response"):
                    flow.finish("admin",{"state":"wrong","code":"synthetic-code"})
                post.assert_not_called()
                self.assertEqual(flow.finish("admin",data),{"status":"completed"})
                sent=post.call_args.args[1]
                challenge=base64.urlsafe_b64encode(hashlib.sha256(sent["code_verifier"].encode()).digest()).decode().rstrip("=")
                self.assertEqual(params["code_challenge"],[challenge])
                self.assertEqual(yandex.read_token(),"synthetic-token")
                with self.assertRaisesRegex(yandex.AdapterError,"oauth_no_attempt"):
                    flow.finish("admin",data)

    def test_callback_config_and_landing(self):
        from unittest.mock import patch
        from server import yandex_oauth
        env={"YABOOKS_OAUTH_CLIENT_ID":"own-client","YABOOKS_OAUTH_CLIENT_SECRET":"","YABOOKS_YANDEX_ENABLED":"1"}
        with patch.dict("os.environ",env):
            for url in ("http://example.org/oauth/yandex/callback","https://example.org/wrong","https://example.org/oauth/yandex/callback?x=1"):
                with patch.dict("os.environ",{"YABOOKS_OAUTH_CALLBACK_URL":url}):
                    self.assertFalse(yandex_oauth.callback_available())
            with patch.dict("os.environ",{"YABOOKS_OAUTH_CALLBACK_URL":"https://example.org/oauth/yandex/callback","YABOOKS_OAUTH_CLIENT_ID":yandex_oauth.LEGACY_CLIENT_ID}):
                self.assertFalse(yandex_oauth.callback_available())
        with tempfile.TemporaryDirectory() as tmp:
            with TestClient(create_app(Path(tmp))) as client:
                landing=client.get("/oauth/yandex/callback?code=synthetic-secret&state=x")
                self.assertEqual(landing.status_code,200)
                self.assertNotIn("synthetic-secret",landing.text)
                self.assertEqual(landing.headers["Cache-Control"],"no-store")
                self.assertIn("history.replaceState",landing.text)
                url="/api/v1/yandex/callback/"
                self.assertEqual(client.post(url+"finish",json={}).status_code,401)
                set_password(Path(tmp)/"yabooks.sqlite3",PASSWORD)
                client.post("/api/v1/auth/login",json={"username":"admin","password":PASSWORD})
                self.assertEqual(client.post(url+"finish",json={},headers={"sec-fetch-site":"cross-site"}).status_code,403)


    def test_oauth_no_unregistered_default_and_existing_token_preserved(self):
        from unittest.mock import patch
        from server import yandex,yandex_oauth
        with tempfile.TemporaryDirectory() as tmp:
            tokenfile=Path(tmp)/"secrets"/"yandex"/"token.txt"
            with patch.object(yandex,"TOKEN",tokenfile):
                yandex.save_token("previous-synthetic-token")
                for value in ("",yandex_oauth.LEGACY_CLIENT_ID):
                    env={"YABOOKS_OAUTH_CLIENT_ID":value,"YABOOKS_OAUTH_CLIENT_SECRET":"","YABOOKS_YANDEX_ENABLED":"1","YABOOKS_OAUTH_CALLBACK_URL":"https://example.org/oauth/yandex/callback"}
                    with patch.dict("os.environ",env),patch.object(yandex_oauth,"post") as post:
                        self.assertFalse(yandex_oauth.available())
                        self.assertFalse(yandex_oauth.implicit_available())
                        self.assertFalse(yandex_oauth.callback_available())
                        with self.assertRaisesRegex(yandex.AdapterError,"oauth_not_configured"):
                            yandex_oauth.DeviceFlow().start("admin")
                        with self.assertRaisesRegex(yandex.AdapterError,"oauth_not_configured"):
                            yandex_oauth.ImplicitFlow().start("admin")
                        post.assert_not_called()
                        self.assertEqual(yandex.read_token(),"previous-synthetic-token")
                        self.assertTrue(yandex.configured())

    def test_audio_limits_persist_and_validate(self):
        from server import audio_limits
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            with TestClient(create_app(root)) as client:
                endpoint="/api/v1/settings/audio-limits"
                self.assertEqual(client.get(endpoint).status_code,401)
                set_password(root/"yabooks.sqlite3",PASSWORD)
                client.post("/api/v1/auth/login",json={"username":"admin","password":PASSWORD})
                values=client.get(endpoint).json()
                self.assertEqual(values["source_mib"],16384)
                self.assertEqual(values["processing_workers"],1)
                capacity=client.get("/api/v1/settings/audio-capacity")
                self.assertEqual(capacity.status_code,200)
                self.assertGreaterEqual(capacity.json()["available_cpus"],1)
                updated={**values,"source_mib":32768,"output_mib":8192,"timeout_minutes":1440,"processing_workers":4}
                self.assertEqual(client.post(endpoint,json=updated).json(),updated)
                self.assertEqual(audio_limits.load(root/"yabooks.sqlite3").output_bytes,8192*1024**2)
                self.assertEqual(client.post(endpoint,json={**updated,"source_mib":0}).status_code,422)
                self.assertEqual(client.post(endpoint,json={**updated,"processing_workers":9}).status_code,422)
                self.assertEqual(client.post(endpoint,json=updated,headers={"sec-fetch-site":"cross-site"}).status_code,403)
                self.assertEqual(client.get(endpoint).json(),updated)

    def test_audio_limits_source_and_output_are_independent(self):
        from server import audio_limits,prepare_audio
        from unittest.mock import patch
        limits=audio_limits.AudioLimits(source_mib=64,output_mib=128,chapter_mib=128)
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            src=root/"source.m4a"
            with src.open("wb") as f:
                f.truncate(65*1024**2)
            with self.assertRaisesRegex(prepare_audio.AudioError,"audio_source_limit"):
                prepare_audio.render([(1,"Chapter",src)],{},"","m4a",root/"out.zip",limits=limits)
            out=root/"oversize.zip"
            with out.open("wb") as f:
                f.truncate(129*1024**2)
            with self.assertRaisesRegex(prepare_audio.AudioError,"audio_output_limit"):
                prepare_audio.validate(out,"m4a",lambda:None,limits=limits)
            with patch.dict("os.environ",audio_limits.child_env(limits)):
                self.assertEqual(audio_limits.current().source_mib,64)
                self.assertEqual(audio_limits.current().output_mib,128)


    def test_storage_settings_new_paths_and_old_artifacts(self):
        from server import storage,queue
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            mounted=root/"mounted"
            mounted.mkdir()
            with patch.object(storage,"ROOT",mounted),TestClient(create_app(root)) as client:
                db=root/"yabooks.sqlite3"
                set_password(db,PASSWORD)
                client.post("/api/v1/auth/login",json={"username":"admin","password":PASSWORD})
                old=queue.create(db,"https://example.org/old","Old","epub")
                queue.claim(db,("pending",))
                oldfile=root/"results"/(old["id"]+".epub")
                oldfile.write_bytes(b"old")
                queue.finish(db,old["id"],"completed",3)
                endpoint="/api/v1/settings/storage"
                settings={"work":"/storage/work","books":"/storage/books","audio":"/storage/audio","comics":"/storage/comics","export":"/storage/export"}
                self.assertEqual(client.post(endpoint,json=settings).status_code,200)
                self.assertTrue((mounted/"work").is_dir())
                self.assertIn("/storage/books",client.get(endpoint).json()["choices"])
                self.assertEqual(client.get("/api/v1/downloads/"+old["id"]+"/file").content,b"old")
                new=queue.create(db,"https://example.org/new","New","epub")
                claimed=queue.claim(db,("pending",))
                self.assertEqual(claimed["result_dir"],"/storage/books")
                self.assertEqual(claimed["work_dir"],"/storage/work")
                part=storage.work_file(db,claimed)
                part.write_bytes(b"new")
                final=storage.result_file(db,claimed)
                storage.publish(part,final,lambda:None)
                queue.finish(db,new["id"],"completed",3)
                self.assertEqual(client.get("/api/v1/downloads/"+new["id"]+"/file").content,b"new")
                self.assertEqual(client.post(endpoint,json={**settings,"books":"/etc"}).status_code,422)
                self.assertEqual(client.post(endpoint,json={**settings,"export":"/storage/books/import"}).status_code,422)
                (mounted/"link").symlink_to(root/"results",target_is_directory=True)
                self.assertEqual(client.post(endpoint,json={**settings,"books":"/storage/link"}).status_code,409)
                self.assertEqual(client.post(endpoint,json={**settings,"books":"/storage/other"}).status_code,200)
                self.assertEqual(client.get("/api/v1/downloads/"+new["id"]+"/file").content,b"new")

    def test_storage_cross_device_publication(self):
        import errno
        import os
        from unittest.mock import patch
        from server import storage
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            src=root/"source.part"
            dst=root/"result.epub"
            src.write_bytes(b"sample")
            replace=os.replace
            def move(a,b):
                if a==src:
                    raise OSError(errno.EXDEV,"cross device")
                return replace(a,b)
            with patch.object(storage.os,"replace",side_effect=move):
                storage.publish(src,dst,lambda:None)
            self.assertEqual(dst.read_bytes(),b"sample")
            self.assertEqual(src.read_bytes(),b"sample")
            self.assertEqual(list(root.glob(".publish-*")),[])


    def test_storage_browser_and_create_folder(self):
        from server import storage
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            mounted=root/"mounted"
            mounted.mkdir()
            (mounted/"Audio").mkdir()
            (mounted/"Audio"/"Series").mkdir()
            (mounted/".hidden").mkdir()
            (mounted/"outside").symlink_to(root,target_is_directory=True)
            (mounted/"regular.txt").write_text("not a folder")
            with patch.object(storage,"ROOT",mounted),TestClient(create_app(root)) as client:
                url="/api/v1/settings/storage"
                self.assertEqual(client.get(url+"/browse").status_code,401)
                set_password(root/"yabooks.sqlite3",PASSWORD)
                client.post("/api/v1/auth/login",json={"username":"admin","password":PASSWORD})
                roots=client.get(url+"/browse").json()
                self.assertFalse(roots["writable"])
                self.assertIn("/storage",[i["path"] for i in roots["items"]])
                listing=client.get(url+"/browse",params={"path":"/storage","role":"audio"}).json()
                self.assertEqual([i["name"] for i in listing["items"]],["Audio"])
                nested=client.get(url+"/browse",params={"path":"/storage/Audio","role":"audio"}).json()
                self.assertEqual(nested["parent"],"/storage")
                self.assertEqual(nested["items"][0]["name"],"Series")
                for path in ("/etc","/data","/storage/../data","/storage/outside","/storage/.hidden"):
                    self.assertEqual(client.get(url+"/browse",params={"path":path,"role":"audio"}).status_code,409)
                request={"path":"/storage/Audio","name":"Новая папка","role":"audio"}
                self.assertEqual(client.post(url+"/folder",json=request,headers={"sec-fetch-site":"cross-site"}).status_code,403)
                self.assertEqual(client.post(url+"/folder",json={**request,"name":"../escape"}).status_code,409)
                created=client.post(url+"/folder",json=request)
                self.assertEqual(created.status_code,200)
                self.assertEqual(created.json()["path"],"/storage/Audio/Новая папка")
                self.assertTrue((mounted/"Audio"/"Новая папка").is_dir())
                self.assertEqual(client.post(url+"/folder",json=request).status_code,409)
                self.assertEqual(client.get(url).json()["settings"]["audio"],"/data/results")

    def test_storage_universal_mounted_roots(self):
        from server import storage
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            mounted=root/"mounted"
            drop=root/"drop"
            external=root/"extra"
            for p in (mounted,drop,external):
                p.mkdir()
            roots={"/storage":mounted,"/bookorbit-drop":drop,"/library":external}
            with patch.object(storage,"mounted_roots",return_value=roots), TestClient(create_app(root)) as client:
                url="/api/v1/settings/storage"
                set_password(root/"yabooks.sqlite3",PASSWORD)
                client.post("/api/v1/auth/login",json={"username":"admin","password":PASSWORD})
                for role in storage.FIELDS:
                    listing=client.get(url+"/browse",params={"path":"/","role":role}).json()
                    self.assertEqual(set(i["path"] for i in listing["items"]),{"/storage","/bookorbit-drop","/data/results","/data/work","/library"})
                    created=client.post(url+"/folder",json={"path":"/bookorbit-drop","name":role,"role":role})
                    self.assertEqual(created.status_code,200,created.text)
                    self.assertEqual(created.json()["parent"],"/bookorbit-drop")
                    self.assertEqual(client.get(url+"/browse",params={"path":"/library","role":role}).status_code,200)
                    self.assertEqual(client.get(url+"/browse",params={"path":"/data","role":role}).status_code,409)
                settings={role:"/bookorbit-drop/"+role for role in storage.FIELDS}
                self.assertEqual(client.post(url,json=settings).status_code,200)
                self.assertEqual(client.get(url).json()["settings"],{**settings,"export_layout":"flat","export_audio_layout":"author_series_book","export_template":"","export_audio_template":""})
                self.assertIn("/bookorbit-drop/export_audio",client.get(url).json()["choices"])
                self.assertEqual(client.post(url,json={**settings,"export_audio":"/library/new/audio"}).status_code,200)
                self.assertTrue((external/"new"/"audio").is_dir())
                self.assertEqual(client.post(url,json={**settings,"export_audio":"/bookorbit-drop/work/unsafe"}).status_code,422)
                self.assertEqual(client.post(url,json={**settings,"audio":"/etc"}).status_code,422)
                (drop/"symlink").symlink_to(root,target_is_directory=True)
                self.assertEqual(client.post(url,json={**settings,"audio":"/bookorbit-drop/symlink"}).status_code,409)

    def test_storage_folder_dialog_markup(self):
        from server.dashboard import DASHBOARD
        html=DASHBOARD.split("<script>")[0]
        self.assertIn('<dialog id="folderdialog"',html)
        for role in ("work","books","audio","comics","export","export_audio"):
            self.assertIn('data-folder-role="'+role+'"',html)
        self.assertIn('id="folderchoose"',html)


    def test_resume_cache_integrity_and_interrupted_audio(self):
        import asyncio
        from unittest.mock import Mock,AsyncMock,patch
        from server import yandex,prepare_audio,resume_cache
        url="https://books.yandex.ru/audiobooks/sample123"
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            cache=root/"cache"
            cache.mkdir(mode=0o700)
            target=root/"book.zip"
            client=Mock()
            client.client.headers={"auth-token":"synthetic"}
            client.api_get=AsyncMock(return_value={"tracks":[{"number":n,"title":"Chapter "+str(n),"offline":{"max_bit_rate":{"url":"https://audio.bookmate.ru/"+str(n)+".m3u8?sig=x"}}} for n in (1,2)]})
            calls=[]
            fail=True
            def fetch(link,path,token,limit,on_bytes=None,**kwargs):
                calls.append(link)
                path.write_bytes(b"synthetic")
                if fail and "/2.m4a" in link:
                    raise yandex.AdapterError("yandex_network_error")
                return 9
            def run():
                return asyncio.run(yandex.export_audio(client,{"audiobook":{"can_be_read":True}},{"title":"Test"},url,target,"m4a",prepare_audio))
            with patch.dict("os.environ",{resume_cache.ENV:str(cache)}),patch.object(yandex,"fetch_audio_file",side_effect=fetch),patch.object(prepare_audio,"render") as render:
                self.assertEqual(run(),4)
                self.assertEqual(resume_cache.read_record(cache/"listing")["chapters_total"],2)
                self.assertTrue((cache/"1.json").is_file())
                self.assertFalse((cache/"2.json").exists())
                fail=False
                for track in client.api_get.return_value["tracks"]:
                    track["offline"]["max_bit_rate"]["url"]=track["offline"]["max_bit_rate"]["url"].replace("sig=x","sig=renewed")
                self.assertEqual(run(),0)
                self.assertEqual(len(calls),3)
                self.assertIn("/2.m4a",calls[-1])
                render.assert_called_once()
                (cache/"1.m4a").write_bytes(b"corrupted")
                self.assertEqual(run(),0)
                self.assertEqual(len(calls),4)
                self.assertIn("/1.m4a",calls[-1])
                self.assertNotIn("synthetic",(cache/"1.json").read_text())

    def test_yandex_anonymous_catalogue_search(self):
        import json
        import httpx
        from server import yandex_search, yandex
        from unittest.mock import patch
        calls=[]
        def handler(request):
            calls.append(request)
            self.assertEqual(str(request.url),yandex_search.URL)
            self.assertNotIn("auth-token",request.headers)
            self.assertNotIn("authorization",request.headers)
            self.assertEqual(json.loads(request.content)["variables"]["query"]["query"],"Дозор")
            return httpx.Response(200,json={"data":{"search":{"page":[
                {"__typename":"TextBook","book":{"uuid":"abc123","name":"Дозор","authors":[{"name":"Автор"}],"cover":{"url":"https://api.bookmate.ru/assets/books-covers/ab/cd/abc123-ipad.png?image_hash=0123456789abcdef0123456789abcdef"}}},
                {"__typename":"AudioBook","book":{"uuid":"audio123","name":"Дозор"},"narrators":[{"name":"Чтец"}]},
                {"__typename":"Series","uuid":"series123","name":"Серия","items":{"total":3}},
                {"__typename":"TextSerial","book":{"uuid":"serial123","name":"Сериал"},"episodes":{"total":9}},
                {"__typename":"User","uuid":"private","name":"Не показывать"},
                {"__typename":"TextBook","book":{"uuid":"../bad","name":"Bad"}}
            ],"cursor":"next"}}})
        result=yandex_search.search("Дозор",transport=httpx.MockTransport(handler))
        self.assertEqual([x["format"] for x in result["items"]],["epub","audio","series","serial"])
        self.assertEqual(result["items"][1]["narrators"],"Чтец")
        self.assertEqual(result["items"][2]["parts_count"],3)
        self.assertEqual(result["items"][3]["source_url"],"https://books.yandex.ru/serials/serial123")
        self.assertEqual(result["items"][3]["parts_count"],9)
        self.assertEqual(result["items"][0]["source_url"],"https://books.yandex.ru/books/abc123")
        self.assertEqual(result["items"][0]["cover_url"],"https://api.bookmate.ru/assets/books-covers/ab/cd/abc123-ipad.png?image_hash=0123456789abcdef0123456789abcdef")
        self.assertNotIn("cover_url",result["items"][1])
        self.assertEqual(result["next"],"next")
        self.assertEqual(len(calls),1)
        for status in (401,403,302,429):
            with self.assertRaises(yandex.AdapterError):
                yandex_search.search("Дозор",transport=httpx.MockTransport(lambda r:httpx.Response(status,headers={"Location":"https://example.org"})))
        with self.assertRaises(yandex.AdapterError):
            yandex_search.normalize({"errors":[{"message":"denied"}]})
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            with TestClient(create_app(root)) as client:
                url="/api/v1/yandex/search?q=Дозор"
                self.assertEqual(client.post(url,json={}).status_code,401)
                set_password(root/"yabooks.sqlite3",PASSWORD)
                client.post("/api/v1/auth/login",json={"username":"admin","password":PASSWORD})
                with patch.object(yandex_search,"search",return_value=result):
                    self.assertEqual(client.post(url,json={}).json(),result)

    def test_theme_selector_and_sidebar_account(self):
        from server.layout import workspace_start, UI_CSS, UI_JS
        from server.dashboard import DASHBOARD
        for active in (None,"users"):
            html=workspace_start(active)
            header=html.split("</header>",1)[0]
            nav=html.split("<nav ",1)[1].split("</nav>",1)[0]
            self.assertIn('class="thememenu"',header)
            for theme in ("system","light","dark"):
                self.assertIn('data-theme-choice="'+theme+'"',header)
            self.assertNotIn('id="accountname"',header)
            self.assertNotIn('id="logout"',header)
            self.assertIn('class="navaccount"',nav)
            self.assertIn('id="accountname"',nav)
            self.assertIn('id="logout"',nav)
        self.assertIn(':root[data-theme="light"]{color-scheme:light}',UI_CSS)
        self.assertIn(':root[data-theme="dark"]{color-scheme:dark}',UI_CSS)
        self.assertIn("localStorage.getItem(themeKey)",UI_JS)
        self.assertIn("localStorage.setItem(themeKey,value)",UI_JS)
        self.assertIn("document.documentElement.dataset.theme=value",UI_JS)
        self.assertIn('data-settings-group="system"',DASHBOARD)
        self.assertIn('href="/api/v1/health"',DASHBOARD)
        self.assertIn("system-health-check",DASHBOARD)

    def test_shared_theme_readability_and_touch_targets(self):
        from server.layout import UI_CSS
        for token in ("--app-field:light-dark(", "--app-raised:light-dark(",
                      "--app-control-line:light-dark(", "--app-placeholder:light-dark("):
            self.assertIn(token,UI_CSS)
        self.assertIn("min-height:38px;padding:7px 12px;font-size:.9375rem",UI_CSS)
        self.assertIn("min-height:44px",UI_CSS)
        self.assertIn("::placeholder{color:var(--app-placeholder);opacity:1}",UI_CSS)
        self.assertIn(":focus-visible",UI_CSS)
        self.assertIn(".workspace .yandex-search-group{border:0",UI_CSS)
        self.assertIn("@media(max-width:740px)",UI_CSS)
        self.assertIn("width:72px;height:108px",UI_CSS)

    def test_yandex_search_direct_cover_policy(self):
        from server import yandex_search
        from server.dashboard import DASHBOARD
        good="https://api.bookmate.ru/assets/books-covers/a/b/test-ipad.png"
        self.assertEqual(yandex_search.public_cover_url({"url":good}),good)
        self.assertEqual(yandex_search.public_cover_url({"url":good.replace("api.bookmate.ru","api.bookmate.yandex.net")}),good.replace("api.bookmate.ru","api.bookmate.yandex.net"))
        for bad in (good.replace("https:","http:"),good.replace("api.bookmate.ru","api.bookmate.ru.evil.example"),
                    good.replace("api.bookmate.ru","user@api.bookmate.ru"),good.replace(".png",".svg"),
                    good.replace("/assets/","/api/v5/"),good+"?auth-token=secret",good+"#fragment",
                    good.replace("/a/b/","/../b/"),good.replace("/a/b/","/%2e%2e/b/"),"data:image/png;base64,abc"):
            self.assertIsNone(yandex_search.public_cover_url({"url":bad}))
        self.assertIn("image.loading='lazy'",DASHBOARD)
        self.assertIn("image.referrerPolicy='no-referrer'",DASHBOARD)
        self.assertIn("image.src=item.cover_url",DASHBOARD)
        with tempfile.TemporaryDirectory() as tmp:
            with TestClient(create_app(Path(tmp))) as client:
                csp=client.get("/login").headers["Content-Security-Policy"]
                self.assertIn("img-src 'self' https://api.bookmate.ru/assets/ https://api.bookmate.yandex.net/assets/;",csp)
                self.assertIn("connect-src 'self';",csp)

    def test_yandex_public_search_handoff(self):
        from server.dashboard import DASHBOARD
        from html.parser import HTMLParser
        class SearchForm(HTMLParser):
            def __init__(self):
                super().__init__()
                self.active=False
                self.attrs=None
                self.query=None
            def handle_starttag(self,tag,attrs):
                attrs=dict(attrs)
                if tag=="form" and attrs.get("id")=="yandex-search-form":
                    self.active=True
                    self.attrs=attrs
                elif self.active and tag=="input":
                    self.query=attrs
            def handle_endtag(self,tag):
                if tag=="form":
                    self.active=False
        parser=SearchForm()
        parser.feed(DASHBOARD)
        self.assertEqual(parser.attrs["action"],"https://books.yandex.ru/search")
        self.assertEqual(parser.attrs["method"],"get")
        self.assertEqual(parser.attrs["target"],"_blank")
        self.assertIn("noopener",parser.attrs["rel"])
        self.assertEqual(parser.query["name"],"query")
        self.assertIn('id="yandexadd"',DASHBOARD)

    def test_ui005_shared_shell_and_dialogs(self):
        from server.dashboard import DASHBOARD
        from server.user_ui import USERS_ADMIN
        from server.layout import UI_JS
        self.assertIn('id="source-tabs"',DASHBOARD)
        self.assertIn('id="tab-direct"',DASHBOARD)
        self.assertNotIn('id="download-tabs"',DASHBOARD)
        self.assertIn("scope=all&limit=",DASHBOARD)
        self.assertIn("if(name===\'history\')name=\'downloads\'",DASHBOARD)
        self.assertIn('id="settings-tabs"',DASHBOARD)
        self.assertIn("panel.hidden=!active",DASHBOARD)
        for group in ("yandex","profiles","storage","export","limits","opds","integration","system"):
            self.assertIn('data-settings-group="'+group+'"',DASHBOARD)
        self.assertIn("goTab('direct')",DASHBOARD)
        for html in (DASHBOARD,USERS_ADMIN):
            self.assertIn('class="navaccount"',html)
            self.assertIn('id="logout"',html)
            self.assertIn("YaUI.ask(",html)
            self.assertNotRegex(html,r"(?<![A-Za-z])(?:alert|confirm|prompt)\(")
        self.assertIn("showModal()",UI_JS)
        self.assertIn("resolve(accepted)",UI_JS)
        self.assertIn("textContent=String(message)",UI_JS)

    def test_completed_job_card_layout(self):
        from server.dashboard import DASHBOARD
        result=DASHBOARD.split("function audioResult(",1)[1].split("function audioActions(",1)[0]
        self.assertIn("audioresultgrid",result)
        self.assertIn("const root=document.createElement('details')",result)
        self.assertIn("summary.append(heading,change)",result)
        self.assertIn("openResults.has(card.id)",DASHBOARD)
        self.assertNotIn("root.open=true",result)
        self.assertIn("Изменение размера",result)
        self.assertIn("Главы и длительность",result)
        actions=DASHBOARD.split("function audioActions(",1)[1].split("function elapsedText(",1)[0]
        self.assertIn("actions.append(b)",actions)
        self.assertIn("actions.append(convert)",actions)
        self.assertIn("panels.append(panel)",actions)
        self.assertIn("aria-expanded",actions)
        self.assertIn("audioActions(j,actions,panels)",DASHBOARD)
        self.assertIn("summary.textContent='Детали'",DASHBOARD)
        self.assertNotIn("summary.textContent='Подробнее и действия'",DASHBOARD)
        self.assertIn("del.className='danger';actions.append(del)",DASHBOARD)
        self.assertIn("Удалить локальный скачанный файл и запись истории?",DASHBOARD)

    def test_parallel_worker_budget_uses_chapter_sizes(self):
        from unittest.mock import patch
        from server import prepare_audio as audio,audio_limits
        limits=audio_limits.AudioLimits(processing_workers=8)
        free=int(89.18*1024**3)
        sizes=[112*1024**2]*116
        def available(path,settings,extra=0):
            return free>=settings.reserve_mib*1024**2+extra
        with patch.object(audio_limits,"available_cpus",return_value=4),patch.object(audio_limits,"has_space",side_effect=available):
            self.assertEqual(audio.effective_workers(limits,Path("."),116,sizes),4)
            self.assertEqual(audio.effective_workers(limits,Path("."),116),4)
            self.assertEqual(audio.effective_workers(limits,Path("."),2,sizes[:2]),2)
            free=limits.reserve_mib*1024**2+2*(4*max(sizes)+8*1024**2)*2
            self.assertEqual(audio.effective_workers(limits,Path("."),116,sizes),2)
        with patch.object(audio_limits,"available_cpus",return_value=2),patch.object(audio_limits,"has_space",return_value=True):
            self.assertEqual(audio.effective_workers(limits,Path("."),116,sizes),2)

    def test_parallel_audio_chapters_order_and_resume(self):
        from unittest.mock import patch
        from threading import Barrier, Lock
        from server import prepare_audio as audio, audio_limits, resume_cache
        import zipfile
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            cache=root/"rendered"
            cache.mkdir(mode=0o700)
            source=root/"source.m4a"
            audio.run(["ffmpeg","-nostdin","-v","error","-f","lavfi","-i","sine=frequency=440:duration=1","-c:a","aac",str(source)])
            chapters=[(n,str(n),source) for n in (1,2,3,4)]
            limits=audio_limits.AudioLimits(processing_workers=2)
            barrier=Barrier(2)
            lock=Lock()
            calls=[]
            original=audio.run
            def wrapped(args,*a,**kw):
                if args[0]=="ffmpeg":
                    with lock:
                        calls.append(args)
                    barrier.wait(timeout=15)
                return original(args,*a,**kw)
            events=[]
            with patch.dict("os.environ",{resume_cache.RENDER_ENV:str(cache)}),patch.object(audio,"effective_workers",return_value=2):
                with patch.object(audio,"run",side_effect=wrapped):
                    result=audio.render(chapters,{},"","m4a",root/"parallel.zip",vbr="balanced",limits=limits,report=lambda stage,**fields:events.append((stage,fields)))
                self.assertEqual(len(calls),4)
                self.assertTrue(all("-threads:a" in cmd for cmd in calls))
                with zipfile.ZipFile(root/"parallel.zip") as z:
                    self.assertEqual([n for n in z.namelist() if n.endswith(".m4a")],["01.m4a","02.m4a","03.m4a","04.m4a"])
                self.assertEqual(result["chapters"],4)
                with patch.object(audio,"run",wraps=audio.run) as run:
                    audio.render(chapters,{},"","m4a",root/"resumed.zip",vbr="balanced",limits=limits)
                    self.assertFalse(any(c.args[0][0]=="ffmpeg" for c in run.call_args_list))
                self.assertTrue(any(f.get("processing_workers")==2 for _,f in events))
                self.assertEqual([f["chapters_done"] for s,f in events if s=="processing"],[0,1,2,3,4])
            with patch.object(audio_limits,"has_space",return_value=False):
                self.assertEqual(audio.effective_workers(limits,root,4),1)

    def test_audio_result_persistence_and_real_measurements(self):
        from server import prepare_audio as audio,queue,progress
        from server.app import initialize
        from server.dashboard import DASHBOARD
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            db=root/"yabooks.sqlite3"
            initialize(db)
            source=root/"source.m4a"
            audio.run(["ffmpeg","-nostdin","-v","error","-f","lavfi","-i","sine=frequency=440:duration=1","-c:a","aac",str(source)])
            out=root/"result.zip"
            stats=audio.render([(1,"Chapter",source)],{},"","mp3",out,bitrate=96)
            self.assertEqual(stats["source_audio_bytes"],source.stat().st_size)
            self.assertEqual(stats["result_bytes"],out.stat().st_size)
            self.assertEqual(stats["source"]["codecs"],["aac"])
            self.assertEqual(stats["result"]["codecs"],["mp3"])
            j=queue.create(db,"https://books.yandex.ru/audiobooks/sample123","Test","mp3","yandex")
            queue.claim(db,("yandex",))
            part=root/"work.part"
            progress.begin(part)
            try:
                with patch.dict("os.environ",{progress.RESULT_ENV:"1"}):
                    progress.write_audio_result(out,stats)
                progress.capture_audio_result(part,out,source.stat().st_size)
                actual=progress.audio_result(part)
                self.assertEqual(actual["source_file_bytes"],source.stat().st_size)
                self.assertTrue(queue.finish(db,j["id"],"completed",out.stat().st_size,audio_result=actual))
            finally:
                progress.end(part)
            initialize(db)
            self.assertEqual(progress.attach(db,queue.get(db,j["id"]))["audio_result"],actual)
            self.assertIn("Результат обработки",DASHBOARD)
            result_ui=DASHBOARD.split("function audioResult(",1)[1].split("function audioActions(",1)[0]
            self.assertIn("root.className='audioresult'",result_ui)
            self.assertNotIn("root.className='liveprogress'",result_ui)

    def test_render_resume_reuses_only_verified_completed_chapters(self):
        from unittest.mock import patch
        from server import prepare_audio as audio,resume_cache
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            cache=root/"rendered"
            cache.mkdir(mode=0o700)
            source=root/"source.m4a"
            audio.run(["ffmpeg","-nostdin","-v","error","-f","lavfi","-i","sine=frequency=440:duration=1","-c:a","aac",str(source)])
            chapters=[(1,"First",source),(2,"Second",source)]
            def interrupted(stage,**fields):
                if stage=="processing" and fields.get("chapter")==2:
                    raise RuntimeError("interrupted")
            with patch.dict("os.environ",{resume_cache.RENDER_ENV:str(cache)}):
                with self.assertRaises(RuntimeError):
                    audio.render(chapters,{"title":"Test"},"","m4a",root/"first.zip",report=interrupted,vbr="balanced")
                self.assertTrue((cache/"1.json").is_file())
                self.assertFalse((cache/"2.json").exists())
                marker=(cache/"1.json").read_bytes()
                with patch.object(audio,"run",wraps=audio.run) as run:
                    audio.render(chapters,{"title":"Test"},"","m4a",root/"second.zip",vbr="balanced")
                    self.assertEqual(sum(call.args[0][0]=="ffmpeg" for call in run.call_args_list),1)
                self.assertEqual((cache/"1.json").read_bytes(),marker)
                (cache/"1.m4a").write_bytes(b"corrupt")
                with patch.object(audio,"run",wraps=audio.run) as run:
                    audio.render(chapters,{"title":"Test"},"","m4a",root/"third.zip",vbr="balanced")
                    self.assertEqual(sum(call.args[0][0]=="ffmpeg" for call in run.call_args_list),1)
                with patch.object(audio,"run",wraps=audio.run) as run:
                    audio.render(chapters,{"title":"Test"},"","m4a",root/"fourth.zip",vbr="high")
                    self.assertEqual(sum(call.args[0][0]=="ffmpeg" for call in run.call_args_list),2)

    def test_paused_progress_from_persistent_cache(self):
        from server import queue,storage,resume_cache,progress
        from server.app import initialize
        from server.dashboard import DASHBOARD
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/"yabooks.sqlite3"
            initialize(db)
            (Path(tmp)/"results").mkdir()
            j=queue.create(db,"https://books.yandex.ru/audiobooks/sample123","Test","m4a","yandex")
            claimed=queue.claim(db,("yandex",))
            part=storage.work_file(db,claimed)
            root,attempt=resume_cache.prepare(part)
            cache=resume_cache.Cache(root/"chapters")
            resume_cache.private_dir(root/"rendered",True)
            temp=cache.begin(1,".m4a")
            temp.write_bytes(b"first")
            cache.commit(1,".m4a","a"*64,temp,5)
            partial=cache.begin(2,".m4a")
            partial.write_bytes(b"partial")
            queue.transition(db,j["id"],"pause")
            view=progress.attach(db,queue.get(db,j["id"]))["progress"]
            self.assertEqual(view["chapters_done"],1)
            self.assertNotIn("chapters_total",view)
            cache.record_total(3)
            initialize(db)
            queue.recover(db)
            view=progress.attach(db,queue.get(db,j["id"]))["progress"]
            self.assertEqual(view,{"stage":"downloading","chapters_done":1,"chapters_total":3,"bytes_done":5,"saved_only":True})
            self.assertTrue(partial.exists())
            (cache.root/"1.m4a").write_bytes(b"bad")
            self.assertEqual(progress.attach(db,queue.get(db,j["id"]))["progress"]["chapters_done"],0)
            queue.transition(db,j["id"],"restart")
            self.assertNotIn("progress",progress.attach(db,queue.get(db,j["id"])))
        self.assertIn("j.progress?.saved_only===true",DASHBOARD)
        self.assertIn("Сохранённый прогресс",DASHBOARD)

    def test_restart_action_visible_in_main_job_actions(self):
        from server.dashboard import DASHBOARD
        restart=DASHBOARD.split("const restart=document.createElement('button');",1)[1].split("if(['completed','failed','canceled']",1)[0]
        self.assertIn("restart.textContent='Скачать заново'",restart)
        self.assertIn("if(!await YaUI.ask(",restart)
        self.assertIn("'/restart'",restart)
        self.assertIn("actions.insertBefore(restart,actions.lastElementChild)",restart)
        self.assertNotIn("more.append(restart)",restart)
        self.assertIn("j.format==='epub'&&isSerial(j.source_url)",DASHBOARD)

    def test_resume_transitions_and_elapsed(self):
        from server import queue,storage,resume_cache
        from server.app import initialize
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            db=root/"yabooks.sqlite3"
            initialize(db)
            (root/"results").mkdir()
            j=queue.create(db,"https://books.yandex.ru/audiobooks/sample123","Test","mp3","yandex")
            claimed=queue.claim(db,("yandex",))
            part=storage.work_file(db,claimed)
            cache,attempt=resume_cache.prepare(part)
            queue.add_elapsed(db,j["id"],4500)
            self.assertEqual(queue.transition(db,j["id"],"pause")["status"],"paused")
            queue.add_elapsed(db,j["id"],2000)
            self.assertEqual(queue.get(db,j["id"])["elapsed_ms"],4500)
            queue.transition(db,j["id"],"resume")
            self.assertEqual(queue.claim(db,("yandex",))["work_dir"],claimed["work_dir"])
            queue.finish(db,j["id"],"failed",error="test")
            self.assertTrue(cache.exists())
            restarted=queue.transition(db,j["id"],"restart")
            self.assertEqual(restarted["elapsed_ms"],0)
            self.assertEqual(restarted["restart_pending"],1)
            queue.transition(db,j["id"],"cancel")
            self.assertFalse(cache.exists())

    def test_progress_stage_eta(self):
        from server import progress
        from unittest.mock import patch
        with patch.object(progress.time,"monotonic",return_value=10) as clock:
            with tempfile.TemporaryDirectory() as tmp:
                root=Path(tmp)
                db=root/"yabooks.sqlite3"
                from server.app import initialize
                from server import queue,storage
                initialize(db)
                job=queue.create(db,"https://example.org/a","Test","epub","direct")
                job=queue.claim(db)
                part=storage.work_file(db,job)
                progress.begin(part)
                try:
                    progress.update(part,{"stage":"processing","chapters_done":0,"chapters_total":10})
                    clock.return_value=30
                    progress.update(part,{"stage":"processing","chapters_done":5,"chapters_total":10})
                    view=progress.attach(db,{**job,"status":"running"})["progress"]
                    self.assertEqual(view["stage_elapsed_seconds"],20)
                    self.assertEqual(view["stage_eta_seconds"],20)
                finally:
                    progress.end(part)


    def test_serial_merge_and_export(self):
        import asyncio
        import io
        import zipfile
        import httpx
        from unittest.mock import patch
        from server import yandex, engine, metadata, prepare_serial
        def episode(label):
            data=io.BytesIO()
            with zipfile.ZipFile(data,"w") as z:
                z.writestr("META-INF/container.xml",'<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="book.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
                z.writestr("book.opf",'<package xmlns="http://www.idpf.org/2007/opf" version="2.0"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:rights>Test rights</dc:rights></metadata><manifest><item id="page" href="page.xhtml" media-type="application/xhtml+xml"/><item id="css" href="style.css" media-type="text/css"/><item id="toc" href="toc.ncx" media-type="application/x-dtbncx+xml"/></manifest><spine toc="toc"><itemref idref="page"/></spine></package>')
                z.writestr("page.xhtml",'<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Test</title><link rel="stylesheet" href="style.css"/></head><body><p id="start">'+label+'</p></body></html>')
                z.writestr("style.css","p { color: black; }")
                z.writestr("toc.ncx",'<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/"><navMap><navPoint id="p"><navLabel><text>Section</text></navLabel><content src="page.xhtml#start"/></navPoint></navMap></ncx>')
            return data.getvalue()
        originals=[episode("First"),episode("Second")]
        calls=[]
        denied=False
        def handler(req):
            calls.append(req.url.path)
            self.assertEqual(req.url.host,"api.bookmate.yandex.net")
            self.assertEqual(req.headers["auth-token"],"synthetic")
            if req.url.path=="/api/v5/books/serial123":
                return httpx.Response(200,json={"book":{"title":"Synthetic serial","source_type":"serial","episodes_count":2,"can_be_read":True,"language":"en","authors":[{"name":"Author"}]}})
            if req.url.path.endswith("/episodes"):
                return httpx.Response(200,json={"episodes":[{"uuid":"episode"+str(i),"source_type":"serial_episode","parent_uuid":"serial123","position":i,"title":"Chapter "+str(i),"can_be_read":not denied or i==1} for i in (1,2)]})
            for i in (1,2):
                if req.url.path=="/api/v5/books/episode"+str(i)+"/content/v4":
                    return httpx.Response(200,content=originals[i-1],headers={"content-type":"application/epub+zip"})
            self.fail("unexpected request "+req.url.path)
        with tempfile.TemporaryDirectory() as tmp,patch.object(yandex,"read_token",return_value="synthetic"):
            root=Path(tmp)
            target=root/"serial.epub"
            url="https://books.yandex.ru/serials/serial123"
            self.assertEqual(asyncio.run(yandex.export_epub(url,target,"epub",transport=httpx.MockTransport(handler))),0)
            engine.validate(target,"epub",lambda:None)
            self.assertEqual(metadata.read_epub(target)["book_title"],"Synthetic serial")
            with zipfile.ZipFile(target) as z:
                for i,raw in enumerate(originals,1):
                    with zipfile.ZipFile(io.BytesIO(raw)) as original:
                        self.assertEqual(z.read(f"OEBPS/e{i:03d}/page.xhtml"),original.read("page.xhtml"))
                        self.assertEqual(z.read(f"OEBPS/e{i:03d}/style.css"),original.read("style.css"))
                ncx=metadata.xml(z,"OEBPS/toc.ncx")
                self.assertEqual(len(ncx.findall(prepare_serial.NCX+"navMap/"+prepare_serial.NCX+"navPoint")),2)
                package=metadata.xml(z,"OEBPS/content.opf")
                self.assertEqual(package.findtext(metadata.OPF+"metadata/"+metadata.DC+"rights"),"Test rights")
            calls.clear()
            denied=True
            blocked=root/"denied.epub"
            self.assertEqual(asyncio.run(yandex.export_epub(url,blocked,"epub",transport=httpx.MockTransport(handler))),49)
            self.assertFalse(blocked.exists())
            self.assertTrue(all("/content/" not in path for path in calls))

    def test_serial_resume_cache_conditional_get(self):
        import asyncio
        import io
        import os
        import zipfile
        import httpx
        from unittest.mock import patch
        from server import yandex, resume_cache, prepare_serial, progress, queue, storage
        from server.app import initialize
        data=io.BytesIO()
        with zipfile.ZipFile(data,"w") as z:
            z.writestr("META-INF/container.xml",'<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="book.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
            z.writestr("book.opf",'<package xmlns="http://www.idpf.org/2007/opf" version="2.0"><metadata/><manifest><item id="page" href="page.xhtml" media-type="application/xhtml+xml"/><item id="toc" href="toc.ncx" media-type="application/x-dtbncx+xml"/></manifest><spine toc="toc"><itemref idref="page"/></spine></package>')
            z.writestr("page.xhtml",'<html xmlns="http://www.w3.org/1999/xhtml"><body><p>Test</p></body></html>')
            z.writestr("toc.ncx",'<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/"><navMap/></ncx>')
        body=data.getvalue()
        counts=[]
        fail_second=True
        def handler(req):
            if req.url.path.endswith("/serial123"):
                return httpx.Response(200,json={"book":{"title":"Synthetic serial","source_type":"serial","episodes_count":2,"can_be_read":True}})
            if req.url.path.endswith("/episodes"):
                return httpx.Response(200,json={"episodes":[{"uuid":"episode"+str(i),"source_type":"serial_episode","parent_uuid":"serial123","position":i,"title":"Chapter "+str(i),"can_be_read":True} for i in (1,2)]})
            i=1 if "/episode1/" in req.url.path else 2
            etag='W/"synthetic-'+str(i)+'"'
            counts.append((i,req.headers.get("if-none-match")))
            if fail_second and i==2:
                return httpx.Response(503)
            if req.headers.get("if-none-match")==etag:
                return httpx.Response(304,headers={"etag":etag})
            return httpx.Response(200,content=body,headers={"content-type":"application/epub+zip","etag":etag})
        with tempfile.TemporaryDirectory() as tmp,patch.object(yandex,"read_token",return_value="synthetic"):
            root=Path(tmp)
            db=root/"yabooks.sqlite3"
            initialize(db)
            (root/"results").mkdir(exist_ok=True)
            url="https://books.yandex.ru/serials/serial123"
            job=queue.create(db,url,"Test","epub","yandex")
            claimed=queue.claim(db,("yandex",))
            part=storage.work_file(db,claimed)
            cache_root,attempt=resume_cache.prepare(part)
            target=attempt/"result.epub"
            self.assertTrue(resume_cache.eligible(claimed))
            with patch.dict(os.environ,{resume_cache.ENV:str(cache_root/"chapters")}):
                self.assertNotEqual(asyncio.run(yandex.export_epub(url,target,"epub",transport=httpx.MockTransport(handler))),0)
                self.assertFalse(target.exists())
                queue.transition(db,job["id"],"pause")
                self.assertEqual(progress.attach(db,queue.get(db,job["id"]))["progress"]["chapters_done"],1)
                fail_second=False
                counts.clear()
                self.assertEqual(asyncio.run(yandex.export_epub(url,target,"epub",transport=httpx.MockTransport(handler))),0)
                self.assertEqual(counts,[(1,'W/"synthetic-1"'),(2,None)])
                self.assertTrue(target.is_file())
                target.unlink()
                (cache_root/"chapters"/"1.epub").write_bytes(b"bad")
                counts.clear()
                self.assertEqual(asyncio.run(yandex.export_epub(url,target,"epub",transport=httpx.MockTransport(handler))),0)
                self.assertEqual(counts,[(1,None),(2,'W/"synthetic-2"')])
            self.assertTrue(resume_cache.cleanup_job(db,claimed))
            self.assertFalse(cache_root.exists())

    def test_serial_metadata_read_only(self):
        import httpx
        from unittest.mock import patch
        from server import yandex
        from server.dashboard import DASHBOARD
        uid="serial123"
        calls=[]
        def handler(request):
            self.assertEqual(request.url.host,"api.bookmate.yandex.net")
            self.assertEqual(request.headers["auth-token"],"synthetic")
            calls.append(request.url.path)
            if request.url.path=="/api/v5/books/"+uid:
                return httpx.Response(200,json={"book":{"title":"Synthetic serial","source_type":"serial","episodes_count":51,"state":"not_completed","can_be_read":True}})
            self.assertEqual(request.url.path,"/api/v5/books/"+uid+"/episodes")
            page=int(request.url.params["page"])
            start=1 if page==1 else 51
            end=51 if page==1 else 52
            return httpx.Response(200,json={"episodes":[{"uuid":"episode"+str(i),"source_type":"serial_episode","parent_uuid":uid,"position":i,"title":"Chapter "+str(i),"can_be_read":i!=10} for i in range(start,end)]})
        with patch.object(yandex,"enabled",return_value=True),patch.object(yandex,"read_token",return_value="synthetic"):
            for url in ("https://books.yandex.ru/serials/"+uid,
                        "https://books.yandex.ru/reader/"+uid+"?resource=serial&episode=10&episode_uuid=episode10",
                        "https://books.yandex.ru/books/"+uid):
                result=yandex.inspect_book(url,httpx.MockTransport(handler))
                self.assertEqual(result["kind"],"serial")
                self.assertEqual(result["source_url"],"https://books.yandex.ru/serials/"+uid)
                self.assertEqual(len(result["episodes"]),51)
                self.assertEqual(result["episodes"][50]["position"],51)
                self.assertFalse(result["episodes"][9]["can_be_read"])
                self.assertTrue(result["export_supported"])
            self.assertEqual(len(calls),9)
            self.assertTrue(all("/content/" not in path for path in calls))
            for bad in ("https://evil.example/serials/"+uid,
                        "https://books.yandex.ru/reader/"+uid+"?resource=serial&resource=book",
                        "https://books.yandex.ru/serials/"+uid+"?token=bad"):
                with self.assertRaisesRegex(yandex.AdapterError,"yandex_invalid_reference"):
                    yandex.inspect_book(bad,httpx.MockTransport(handler))
            self.assertTrue(yandex.accepts_format("https://books.yandex.ru/serials/"+uid,"epub"))
            with self.assertRaisesRegex(yandex.AdapterError,"serial_incomplete"):
                yandex.inspect_serial_episodes(uid,2,"synthetic",httpx.MockTransport(lambda r:httpx.Response(200,json={"episodes":[{"uuid":"e1","source_type":"serial_episode","parent_uuid":"wrong","position":1}]})))
        self.assertIn("serialBlocked()",DASHBOARD)
        self.assertIn("serialEligible",DASHBOARD)

    def test_collection_slug_and_series_pagination(self):
        import httpx
        from unittest.mock import patch
        from server import yandex
        calls=[]
        def response(request):
            calls.append(str(request.url))
            self.assertEqual(request.url.path,"/api/v5/series/vCglej1S/parts")
            if request.url.params.get("page")=="2":
                return httpx.Response(200,json={"parts":[{"comicbook":{"uuid":"comic123","title":"Comic"}}]})
            return httpx.Response(200,json={"parts":[{"audiobook":{"uuid":"audio123","title":"Audio"}},{"resource_type":"book","resource":{"uuid":"book123","title":"Book"}}],"next_page":"?per_page=50&page=2"})
        with patch.object(yandex,"enabled",return_value=True),patch.object(yandex,"read_token",return_value="synthetic"):
            result=yandex.inspect_collection("https://books.yandex.ru/series/luna-84-vCglej1S",httpx.MockTransport(response))
            self.assertEqual(len(calls),2)
            self.assertEqual([x["format"] for x in result["items"]],["audio","epub","cbz"])
            self.assertEqual([x["position"] for x in result["items"]],["1","2","3"])
            self.assertFalse(result["limited"])
            for status,code in ((404,"yandex_collection_not_found"),(429,"yandex_rate_limit"),(302,"yandex_http_redirect")):
                with self.assertRaisesRegex(yandex.AdapterError,code):
                    yandex.inspect_collection("https://books.yandex.ru/series/luna-84-vCglej1S",httpx.MockTransport(lambda r:httpx.Response(status)))
            with self.assertRaisesRegex(yandex.AdapterError,"yandex_invalid_metadata"):
                yandex.inspect_collection("https://books.yandex.ru/series/luna-84-vCglej1S",httpx.MockTransport(lambda r:httpx.Response(200,json={"unexpected":[]})))

    def test_collection_author_slug_and_select_all_ui(self):
        import httpx
        from unittest.mock import patch
        from server import yandex
        from server.dashboard import DASHBOARD
        def response(request):
            self.assertTrue(request.url.path.startswith("/api/v5/authors/author123/"))
            key=request.url.path.rsplit("/",1)[-1]
            return httpx.Response(200,json={key:[]})
        with patch.object(yandex,"enabled",return_value=True),patch.object(yandex,"read_token",return_value="synthetic"):
            self.assertEqual(yandex.inspect_collection("https://books.yandex.ru/authors/name-author123",httpx.MockTransport(response))["items"],[])
        self.assertIn("check.checked=d.kind==='series'",DASHBOARD)
        self.assertIn("updateSelected()",DASHBOARD)


    def test_resume_identity_preserves_media_variant_and_account(self):
        from server import resume_cache as cache
        url="https://books.yandex.ru/audiobooks/sample123"
        def key(link,token="account",quality="max"):
            return cache.identity(url,quality,token,1,"Chapter",link)
        first="https://audio.bookmate.ru/a.m4a?bitrate=128&sig=old&expires=100"
        second="https://audio.bookmate.ru/a.m4a?expires=200&sig=new&bitrate=128"
        self.assertEqual(key(first),key(second))
        for changed in (second.replace("128","64"),second.replace("/a.m4a","/b.m4a"),second.replace("audio.bookmate.ru","cdn.example.org")):
            self.assertNotEqual(key(first),key(changed))
        self.assertNotEqual(key(first),key(first,token="different"))
        self.assertNotEqual(key(first),key(first,quality="min"))

    def test_resume_identity_observed_signed_path(self):
        from server import resume_cache as cache
        url="https://books.yandex.ru/audiobooks/sample123"
        def key(link,variant="max_bit_rate",token="account",quality="max"):
            return cache.identity(url,quality,token,1,"Chapter",link,variant)
        first="https://audio.bookmate.ru/ab/audio/1/abcdefghijkl/"+("a"*191)+"/mnopqrstuvwx/0001.m4a?sig=old&bitrate=128"
        second=first.replace("a"*191,"b"*191).replace("sig=old","sig=new")
        self.assertEqual(key(first),key(second))
        for length in (128, 188, 190, 191, 192, 256, 512):
            self.assertEqual(key(first),key(second.replace("b"*191,"b"*length)))
        for changed in (second.replace("128","64"),second.replace("0001.m4a","0002.m4a"),
                        second.replace("abcdefghijkl","abcdefghijkz"),second.replace("mnopqrstuvwx","mnopqrstuvwy")):
            self.assertNotEqual(key(first),key(changed))
        self.assertNotEqual(key(first),key(second,variant="min_bit_rate"))
        self.assertNotEqual(key(first),key(second,token="other"))
        self.assertNotEqual(key(first),key(second,quality="min"))
        for old,new in ((first.replace("audio.bookmate.ru","cdn.example.org"),second.replace("audio.bookmate.ru","cdn.example.org")),
                        (first.replace("a"*191,"a"*127),second.replace("b"*191,"b"*127)),
                        (first.replace("a"*191,"a"*513),second.replace("b"*191,"b"*513))):
            self.assertNotEqual(key(old),key(new))
        self.assertNotEqual(cache.previous_identity(url,"max","account",1,"Chapter",first),key(first))

    def test_worker_pause_then_resume_with_renewed_signature(self):
        import asyncio
        from unittest.mock import Mock,AsyncMock,patch
        from server import queue,storage,resume_cache,yandex,engine,prepare_audio
        from server.app import initialize
        url="https://books.yandex.ru/audiobooks/sample123"
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            db=root/"yabooks.sqlite3"
            initialize(db)
            (root/"results").mkdir()
            j=queue.create(db,url,"Test","mp3","yandex")
            client=Mock()
            client.client.headers={"auth-token":"synthetic"}
            client.api_get=AsyncMock()
            calls=[]
            attempt=0
            def fake_fetch(source,target,check,mode,quality,bitrate,vbr,limits=None):
                nonlocal attempt
                attempt+=1
                cache,work=resume_cache.prepare(target)
                client.api_get.return_value={"tracks":[{"number":n,"title":str(n),"offline":{"max_bit_rate":{"url":f"https://audio.bookmate.ru/ab/audio/1/abcdefghijkl/{str(attempt)*(188 if attempt==1 else 191)}/mnopqrstuvwx/{n:04d}.m3u8?sig={attempt}"}}} for n in (1,2,3)]}
                def file_fetch(link,path,token,limit,on_bytes=None,**kwargs):
                    calls.append(link)
                    path.write_bytes(b"synthetic")
                    if attempt==1 and "/0002.m4a" in link:
                        queue.transition(db,j["id"],"pause")
                        check()
                    return 9
                def render(chapters,details,source,mode,target,*args,**kwargs):
                    target.write_bytes(b"result")
                with patch.dict("os.environ",{resume_cache.ENV:str(cache/"chapters")}),patch.object(yandex,"fetch_audio_file",side_effect=file_fetch),patch.object(prepare_audio,"render",side_effect=render):
                    code=asyncio.run(yandex.export_audio(client,{"audiobook":{"can_be_read":True}},{"title":"Test"},source,target,mode,prepare_audio))
                self.assertEqual(code,0)
                return target.stat().st_size
            with patch.object(yandex,"enabled",return_value=True),patch.object(yandex,"fetch",side_effect=fake_fetch),patch.object(prepare_audio,"validate"),patch.object(prepare_audio,"read_tags",return_value={}):
                worker=engine.Worker(db)
                self.assertTrue(worker.run_once())
                paused=queue.get(db,j["id"])
                self.assertEqual(paused["status"],"paused")
                part=storage.work_file(db,paused)
                cache=resume_cache.cache_path(part)
                self.assertTrue((cache/"chapters"/"1.json").is_file())
                marker_before=(cache/"chapters"/"1.json").read_bytes()
                inode_before=(cache/"chapters"/"1.m4a").stat().st_ino
                # Simulate the persistent database/cache and a new process worker.
                worker.close()
                initialize(db)
                queue.recover(db)
                self.assertEqual(queue.get(db,j["id"])["status"],"paused")
                self.assertEqual((cache/"chapters"/"1.json").read_bytes(),marker_before)
                self.assertEqual((cache/"chapters"/"1.m4a").stat().st_ino,inode_before)
                worker=engine.Worker(db)
                queue.transition(db,j["id"],"resume")
                self.assertTrue(worker.run_once())
                self.assertEqual(queue.get(db,j["id"])["status"],"completed")
                self.assertEqual(sum("/0001.m4a" in link for link in calls),1)
                self.assertEqual(sum("/0002.m4a" in link for link in calls),2)
                self.assertEqual(sum("/0003.m4a" in link for link in calls),1)
                self.assertFalse(cache.exists())
