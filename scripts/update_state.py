"""Host-only SQLite backup and update journal. No Docker or network access."""
import json
import os
import re
import sqlite3
import sys
import tempfile
from contextlib import closing
from datetime import datetime
from pathlib import Path

REPO = "ghcr.io/snak84/yabooks-downloader"
STATE = ".yabooks-update.json"
BACKUP = re.compile(r"yabooks\.sqlite3\.pre-\d{8}-\d{6}-\d{6}\.bak")
IMAGE = re.compile(r"sha256:[0-9a-f]{64}")
TAG = re.compile(re.escape(REPO) + r":[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")


def sync_dir(root):
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_json(path, data):
    fd, name = tempfile.mkstemp(prefix=".yabooks-journal-", dir=path.parent)
    temp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(data, out, indent=2)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, path)
        sync_dir(path.parent)
    finally:
        temp.unlink(missing_ok=True)


def checked_db(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("Database or backup must be a regular file")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise ValueError("Database integrity check failed")


def make_backup(root):
    db = root / "yabooks.sqlite3"
    if db.is_symlink() or not db.is_file():
        raise ValueError("Existing database must be a regular file")
    fd, name = tempfile.mkstemp(prefix=".yabooks-backup-", dir=root)
    os.close(fd)
    temp = Path(name)
    try:
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as src:
            with closing(sqlite3.connect(temp)) as dst:
                src.backup(dst)
                dst.commit()
        checked_db(temp)
        with temp.open("rb") as stream:
            os.fsync(stream.fileno())
        target = root / ("yabooks.sqlite3.pre-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f") + ".bak")
        os.replace(temp, target)
        sync_dir(root)
        return target.name
    finally:
        temp.unlink(missing_ok=True)


def load(root):
    path = root / STATE
    if not path.exists() and not path.is_symlink():
        return None
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 8192:
        raise ValueError("Invalid update journal")
    state = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(state, dict) or state.get("status") not in ("pending", "complete"):
        raise ValueError("Invalid update journal")
    if not isinstance(state.get("backup"), str) or not BACKUP.fullmatch(state["backup"]):
        raise ValueError("Invalid backup reference")
    for key in ("previous_image", "target_image"):
        if not isinstance(state.get(key), str) or not TAG.fullmatch(state[key]):
            raise ValueError("Invalid image reference")
    for key in ("previous_id", "target_id"):
        if not isinstance(state.get(key), str) or not IMAGE.fullmatch(state[key]):
            raise ValueError("Invalid image ID")
    if "last_container_id" in state and (not isinstance(state["last_container_id"], str) or not IMAGE.fullmatch(state["last_container_id"])):
        raise ValueError("Invalid previous attempt image ID")
    checked_db(root / state["backup"])
    return state


def prepare(root, old, old_id, new, new_id):
    for image in (old, new):
        if not TAG.fullmatch(image):
            raise ValueError("Unexpected image repository or tag")
    for ident in (old_id, new_id):
        if not IMAGE.fullmatch(ident):
            raise ValueError("Invalid image ID")
    state = load(root)
    if state and state["status"] == "pending":
        if old_id not in (state["previous_id"], state["target_id"], state.get("last_container_id")):
            raise ValueError("Unexpected container image during unfinished update; inspect the journal")
        # A retry (including a newer fixed build) keeps the original backup.
        state.update(target_image=new, target_id=new_id)
    elif state and old_id == new_id == state["target_id"]:
        # Reapplying the same build must not discard its recovery point.
        state.update(status="pending", target_image=new, target_id=new_id)
    else:
        state = dict(status="pending", backup=make_backup(root),
                     previous_image=old, previous_id=old_id,
                     target_image=new, target_id=new_id)
    state["last_container_id"] = old_id
    atomic_json(root / STATE, state)
    return state


def complete(root, target_id):
    state = load(root)
    if not state or state["status"] != "pending" or state["target_id"] != target_id:
        raise ValueError("Update journal does not match verified image")
    state["status"] = "complete"
    atomic_json(root / STATE, state)
    return state


def main():
    action, path, *args = sys.argv[1:]
    root = Path(path).resolve(strict=True)
    if action == "prepare":
        state = prepare(root, *args)
    elif action == "complete":
        state = complete(root, *args)
    elif action == "inspect":
        state = load(root)
        print(state["status"] if state else "none")
        return
    else:
        raise ValueError("Unknown journal action")
    print(root / state["backup"])
    print(state["previous_image"])
    print(state["previous_id"])


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, sqlite3.Error) as exc:
        sys.exit("Update state error: " + str(exc))
