import sqlite3
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from server.app import VERSION, create_app


class ServerTests(unittest.TestCase):
    def test_health_info_and_home(self):
        with tempfile.TemporaryDirectory() as tmp:
            with TestClient(create_app(Path(tmp))) as client:
                self.assertEqual(client.get("/api/v1/health").json(),
                                 {"status": "ok", "version": VERSION, "database": "ready"})
                self.assertFalse(client.get("/api/v1/info").json()["features"]["downloads"])
                self.assertIn("YaBooks Downloader", client.get("/").text)
                self.assertEqual(client.post("/api/v1/downloads", json={}).status_code, 404)

    def test_restart_preserves_instance(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            ids = []
            for _ in range(2):
                with TestClient(create_app(path)):
                    with sqlite3.connect(path / "yabooks.sqlite3") as db:
                        ids.append(db.execute("SELECT value FROM metadata WHERE key='instance_id'").fetchone()[0])
            self.assertEqual(ids[0], ids[1])

    def test_missing_database_is_unhealthy(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            with TestClient(create_app(path)) as client:
                (path / "yabooks.sqlite3").unlink()
                self.assertEqual(client.get("/api/v1/health").status_code, 503)
                self.assertFalse((path / "yabooks.sqlite3").exists())

    def test_unsupported_schema_fails_startup(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            with sqlite3.connect(path / "yabooks.sqlite3") as db:
                db.execute("PRAGMA user_version = 99")
            with self.assertRaises(RuntimeError):
                with TestClient(create_app(path)):
                    pass


if __name__ == "__main__":
    unittest.main()
