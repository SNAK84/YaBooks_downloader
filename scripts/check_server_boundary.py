"""Verify the candidate server tree independently of the inherited CLI.

This local/CI check neither publishes a package nor grants redistribution rights.
Only explicitly selected tracked regular files are copied to a temporary directory.
"""
import ast
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
EXACT = {
    ".dockerignore", ".env.example", "Dockerfile", "compose.yaml",
    "deploy/truenas.yaml", "requirements-server.txt",
    "requirements-server-test.txt", "update.sh",
    "scripts/update_state.py", "scripts/check_truenas_compose.py",
    "scripts/check_server_boundary.py",
    "tests/test_server.py", "tests/test_update_state.py",
    ".github/workflows/server-ci.yml",
}
SERVER_SUFFIXES = {".py", ".svg"}
LEGACY = {"src", "YaBooks_downloader"}


def selected(name):
    path = PurePosixPath(name)
    return name in EXACT or (
        len(path.parts) == 2 and path.parts[0] == "server"
        and (path.suffix in SERVER_SUFFIXES or name == "server/LICENSE-yandex-book-api.txt")
    )


def tracked():
    raw = subprocess.check_output(["git", "ls-files", "--stage", "-z"], cwd=ROOT)
    result = {}
    for entry in raw.split(b"\0"):
        if not entry:
            continue
        meta, name = entry.split(b"\t", 1)
        mode, _, stage = meta.decode("ascii").split()
        name = os.fsdecode(name)
        if selected(name):
            if stage != "0" or mode not in {"100644", "100755"} or name in result:
                raise RuntimeError(f"Unexpected tracked file type or stage: {name}")
            result[name] = mode
    if not EXACT <= result.keys() or "server/LICENSE-yandex-book-api.txt" not in result:
        raise RuntimeError("Required server candidate files are missing")
    if "server/app.py" not in result:
        raise RuntimeError("Server entry point is missing")
    return result


def check_imports(path):
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        names = []
        if isinstance(node, ast.Import):
            names = [item.name for item in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            names = [node.module or ""]
        if any(name.split(".", 1)[0] in LEGACY for name in names):
            raise RuntimeError(f"Legacy CLI import: {path.name}:{node.lineno}")


def main():
    files = tracked()
    with tempfile.TemporaryDirectory(prefix="bookfetch-server-check-") as tmp:
        target = Path(tmp)
        for name, mode in files.items():
            src = ROOT / name
            if src.is_symlink() or not src.is_file() or ROOT not in src.resolve().parents:
                raise RuntimeError(f"Unsafe candidate file: {name}")
            dst = target / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
            dst.chmod(0o755 if mode == "100755" else 0o644)
            if name.startswith("server/") and dst.suffix == ".py":
                check_imports(dst)
        assert not (target / "src").exists()
        assert not (target / "YaBooks_downloader.py").exists()
        assert not (target / "requirements.txt").exists()
        env = os.environ.copy()
        env.pop("PYTHONPATH", None)
        env.pop("PYTHONHOME", None)
        env["PYTHONNOUSERSITE"] = "1"
        # Run real regression tests against only the candidate tree.
        for pattern in ("test_server.py", "test_update_state.py"):
            subprocess.run(
                [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-p", pattern, "-v"],
                cwd=target, env=env, check=True,
            )
        print(f"Server-only boundary: {len(files)} tracked files, isolated regression passed.")


if __name__ == "__main__":
    main()
