"""Check the self-contained TrueNAS template against the CLI image contract."""
import json
import subprocess
from pathlib import Path

root = Path(__file__).resolve().parents[1]


def resolve(path):
    return json.loads(subprocess.check_output(
        ["docker", "compose", "-f", str(root / path), "config", "--format", "json"],
        cwd=root,
    ))["services"]["yabooks"]


template = root / "deploy/truenas.yaml"
assert "${" not in template.read_text(encoding="utf-8")
app = resolve("deploy/truenas.yaml")
cli = resolve("compose.yaml")
assert app["image"] == cli["image"]
assert "build" not in app and "container_name" not in app
assert app["user"] == cli["user"] == "568:3000"
assert app["read_only"] is True
assert "ALL" in app["cap_drop"]
assert "no-new-privileges:true" in app["security_opt"]
assert set(app["environment"]) == set(cli["environment"])
assert all(not app["environment"][key] for key in ("YABOOKS_OAUTH_CLIENT_ID", "YABOOKS_OAUTH_CLIENT_SECRET", "YABOOKS_OAUTH_CALLBACK_URL"))
mounts = app["volumes"]
assert {m["target"] for m in mounts} == {"/data", "/storage", "/bookorbit-drop"}
assert len(mounts) == 3
assert len({m["source"] for m in mounts}) == 3
for mount in mounts:
    assert mount["type"] == "bind"
    assert mount["source"].startswith("/mnt/")
    assert mount["bind"]["create_host_path"] is False
assert any(p["target"] == 8788 and str(p["published"]) == "8788" for p in app["ports"])
print("TrueNAS YAML matches the deployment contract.")
