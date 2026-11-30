import sqlite3
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from server.app import VERSION, create_app, COOKIE
from server.auth import set_password, digest

PASSWORD = "Test-password-123!"


class ServerTests(unittest.TestCase):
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
                self.assertIn("Панель управления", client.get("/").text)
                self.assertEqual(client.post("/api/v1/auth/logout", data={}).status_code, 415)
                self.assertEqual(client.post("/api/v1/auth/logout", json={}, headers={"sec-fetch-site":"cross-site"}).status_code, 403)
                self.assertEqual(client.post("/api/v1/auth/logout", json={}).status_code, 200)
                self.assertEqual(client.get("/api/v1/auth/me", cookies={COOKIE:token}).status_code, 401)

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
