import importlib.util
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

spec = importlib.util.spec_from_file_location("update_state", Path(__file__).resolve().parents[1] / "scripts/update_state.py")
state = importlib.util.module_from_spec(spec)
spec.loader.exec_module(state)
OLD, NEW, FIX = (state.REPO + ":" + s for s in ("old", "new", "fixed"))
OID, NID, FID = ("sha256:" + c * 64 for c in "abc")


class UpdateStateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db = sqlite3.connect(self.root / "yabooks.sqlite3")
        self.addCleanup(self.db.close)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("CREATE TABLE sample (value TEXT)")
        self.db.execute("INSERT INTO sample VALUES ('original')")
        self.db.commit()

    def value(self, name):
        with closing(sqlite3.connect(self.root / name)) as db:
            return db.execute("SELECT value FROM sample").fetchone()[0]

    def test_backup_captures_wal_and_retry_preserves_original(self):
        first = state.prepare(self.root, OLD, OID, NEW, NID)
        self.assertEqual(self.value(first["backup"]), "original")
        self.db.execute("UPDATE sample SET value='migrated'")
        self.db.commit()
        retry = state.prepare(self.root, NEW, NID, FIX, FID)
        self.assertEqual(retry["backup"], first["backup"])
        self.assertEqual(retry["previous_id"], OID)
        self.assertEqual(self.value(retry["backup"]), "original")
        with self.assertRaises(ValueError):
            state.complete(self.root, NID)
        self.assertEqual(state.load(self.root)["status"], "pending")
        state.complete(self.root, FID)
        again = state.prepare(self.root, FIX, FID, FIX, FID)
        self.assertEqual(again["backup"], first["backup"])
        state.complete(self.root, FID)
        next_update = state.prepare(self.root, FIX, FID, NEW, NID)
        self.assertNotEqual(next_update["backup"], first["backup"])
        self.assertEqual(self.value(next_update["backup"]), "migrated")

    def test_retry_when_compose_did_not_replace_container(self):
        first = state.prepare(self.root, OLD, OID, NEW, NID)
        state.prepare(self.root, NEW, NID, FIX, FID)
        # Compose failed before replacing NEW with FIX.
        retry = state.prepare(self.root, NEW, NID, FIX, FID)
        self.assertEqual(retry["backup"], first["backup"])
        self.assertEqual(retry["previous_id"], OID)

    def test_corrupt_backup_stops_retry(self):
        first = state.prepare(self.root, OLD, OID, NEW, NID)
        (self.root / first["backup"]).write_bytes(b"broken")
        with self.assertRaises(sqlite3.Error):
            state.prepare(self.root, NEW, NID, FIX, FID)
        self.assertTrue((self.root / state.STATE).exists())

    def test_wrong_image_and_symlink_are_rejected(self):
        state.prepare(self.root, OLD, OID, NEW, NID)
        with self.assertRaises(ValueError):
            state.prepare(self.root, FIX, FID, NEW, NID)
        journal = self.root / state.STATE
        journal.unlink()
        journal.symlink_to(self.root / "yabooks.sqlite3")
        with self.assertRaises(ValueError):
            state.load(self.root)


if __name__ == "__main__":
    unittest.main()
