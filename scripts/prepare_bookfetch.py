#!/usr/bin/env python3
"""Prepare a local standalone candidate from committed files. Never push or publish."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from check_server_boundary import selected

ROOT = Path(__file__).resolve().parents[1]
OLD = "ghcr.io/snak84/yabooks-downloader"
NEW = "ghcr.io/nyxorlabs/bookfetch"
TEMPLATES = {
    "deploy/bookfetch/README.md": "README.md",
    "deploy/bookfetch/gitignore": ".gitignore",
    "deploy/bookfetch/MIGRATION.md": "docs/MIGRATION.md",
}
DOCS = {"docs/DEPLOY-001.md", "docs/DEPLOY-002.md"}


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def required_replace(text, before, after):
    if before not in text:
        raise ValueError(f"Expected template marker absent: {before!r}")
    return text.replace(before, after)


def transform(name, data):
    text = data.decode("utf-8")
    if name in {"compose.yaml", "deploy/truenas.yaml"}:
        text = required_replace(text, OLD, NEW)
        text = required_replace(text, "  yabooks:\n", "  bookfetch:\n")
        text = text.replace("container_name: yabooks-downloader", "container_name: bookfetch")
        text = text.replace("/mnt/NVME/YaBooks/", "/mnt/NVME/BookFetch/")
        text = text.replace("yabooks-storage", "bookfetch-storage").replace("yabooks-export", "bookfetch-export")
    elif name == ".env.example":
        text = text.replace("/mnt/NVME/YaBooks/", "/mnt/NVME/BookFetch/")
    elif name == "scripts/check_truenas_compose.py":
        text = required_replace(text, '["services"]["yabooks"]', '["services"]["bookfetch"]')
    elif name == "update.sh":
        text = required_replace(text, OLD, NEW)
        text = required_replace(text, '["services"]["yabooks"]', '["services"]["bookfetch"]')
        for command in ("pull", "stop", "exec -T"):
            text = required_replace(text, f"docker compose {command} yabooks", f"docker compose {command} bookfetch")
        text = required_replace(text, "--wait-timeout 180 yabooks", "--wait-timeout 180 bookfetch")
        text = text.replace("existing YaBooks installation", "existing BookFetch Compose installation")
        text = text.replace("Another YaBooks update", "Another BookFetch update")
        text = text.replace("previous YaBooks backups", "previous BookFetch backups")
    elif name == "scripts/update_state.py":
        text = required_replace(text, f'REPO = "{OLD}"', f'REPO = "{NEW}"\nLEGACY_REPO = "{OLD}"')
        text = required_replace(text, "re.escape(REPO) + r", '"(?:" + re.escape(REPO) + "|" + re.escape(LEGACY_REPO) + ")" + r')
        # A legacy recovery journal is readable, but new updates must target BookFetch.
        text = required_replace(text, "    for image in (old, new):", '    if not new.startswith(REPO + ":"):\n        raise ValueError("New image must belong to BookFetch")\n    for image in (old, new):')
    elif name == ".github/workflows/server-ci.yml":
        start = text.index("      - name: Validate standalone BookFetch candidate locally\n")
        end = text.index("      - name: Check dashboard JavaScript syntax\n", start)
        text = text[:start] + text[end:]
        text = required_replace(text, OLD, NEW)
        text = required_replace(text, "branches: [v2]", "branches: [main]")
        text = required_replace(text, "  workflow_dispatch:\n", """  workflow_dispatch:
    inputs:
      publish:
        description: Publish tested image (only after distribution clearance)
        type: boolean
        default: false
""")
        text = required_replace(text, "refs/heads/v2", "refs/heads/main")
        text = text.replace("/mnt/NVME/YaBooks/", "/mnt/NVME/BookFetch/")
        text = required_replace(text, "exec -T yabooks python", "exec -T bookfetch python")
        text = text.replace("yabooks-alpha", "bookfetch-alpha")
        text = required_replace(text,
            "      - name: Publish tested image\n        if: github.event_name != 'pull_request' && github.ref == 'refs/heads/main'",
            "      - name: Publish tested image\n        if: github.repository == 'NyxorLabs/BookFetch' && github.event_name == 'workflow_dispatch' && inputs.publish == true && github.ref == 'refs/heads/main'")
    elif name in DOCS:
        # Keep historical recovery context but adapt commands and image names.
        text = text.replace(OLD, NEW).replace("docker compose stop yabooks", "docker compose stop bookfetch")
        text = text.replace("docker inspect yabooks-downloader", "docker inspect bookfetch").replace("docker port yabooks-downloader", "docker port bookfetch")
        text = text.replace("/mnt/NVME/YaBooks/", "/mnt/NVME/BookFetch/").replace("ветки v2", "ветки main")
    return text.encode("utf-8")


def prepare(output):
    output = output.resolve()
    if output.exists() or output == ROOT or ROOT in output.parents:
        raise ValueError("Choose a new directory outside the source checkout")
    if not output.parent.is_dir():
        raise ValueError("Output parent must already exist")
    commit = git("rev-parse", "HEAD").decode().strip()
    entries = git("ls-tree", "-r", "-z", commit)
    manifest = {}
    seen = set()
    with tempfile.TemporaryDirectory(prefix=".bookfetch-stage-", dir=output.parent) as tmp:
        stage = Path(tmp) / "candidate"
        stage.mkdir(mode=0o700)
        for entry in entries.split(b"\0"):
            if not entry:
                continue
            meta, raw = entry.split(b"\t", 1)
            mode, kind, oid = meta.decode("ascii").split()
            name = raw.decode("utf-8")
            if not (selected(name) or name in TEMPLATES or name in DOCS):
                continue
            if kind != "blob" or mode not in {"100644", "100755"}:
                raise ValueError(f"Nonregular candidate entry: {name}")
            target = TEMPLATES.get(name, name)
            if target in seen:
                raise ValueError(f"Duplicate candidate entry: {target}")
            seen.add(target)
            original = git("cat-file", "blob", oid)
            data = original if name in TEMPLATES else transform(name, original)
            dst = stage / target
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(data)
            dst.chmod(0o755 if mode == "100755" else 0o644)
            manifest[target] = hashlib.sha256(data).hexdigest()
        required = set(TEMPLATES.values()) | DOCS | {"server/app.py", "server/LICENSE-yandex-book-api.txt", "compose.yaml", "deploy/truenas.yaml", ".github/workflows/server-ci.yml"}
        if not required <= seen:
            raise ValueError(f"Missing files: {required - seen}")
        (stage / "SOURCE-MANIFEST.json").write_text(json.dumps({
            "source": "SNAK84/YaBooks_downloader", "commit": commit,
            "status": "local candidate; distribution rights not certified",
            "sha256": manifest,
        }, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        # No history, secrets, installed volumes, or original CLI are copied.
        if output.exists():
            raise ValueError("Output already exists")
        stage.rename(output)
    print(f"Prepared {len(manifest)} files at {output} from {commit}")
    print("Local only. No GitHub or GHCR publication was performed.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    try:
        prepare(parser.parse_args().output)
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        sys.exit(str(exc))
