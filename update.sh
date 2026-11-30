#!/usr/bin/env bash
# Update an existing YaBooks installation. Never prune unrelated Docker objects.
set -Eeuo pipefail

main() {
    cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
    for cmd in git docker python3 flock; do
        command -v "$cmd" >/dev/null || { echo "Required: $cmd" >&2; return 1; }
    done
    local lock config data image container old_data repo current old backup
    lock=$(git rev-parse --git-path yabooks-update.lock)
    exec 9>"$lock"
    flock -n 9 || { echo "Another YaBooks update is running." >&2; return 1; }

    echo "== Fetch update =="
    git pull --ff-only
    config=$(docker compose config --format json | python3 -c '
import json,sys
s=json.load(sys.stdin)["services"]["yabooks"]
mounts=[m for m in s["volumes"] if m.get("target")=="/data"]
if len(mounts)!=1 or mounts[0].get("type")!="bind":
    sys.exit("Updater requires a bind mount at /data")
values=[mounts[0]["source"],s["image"],s["container_name"]]
if any(not isinstance(v,str) or not v or "\n" in v or "\r" in v for v in values):
    sys.exit("Invalid Compose configuration")
print("\n".join(values))
')
    local -a cfg
    mapfile -t cfg <<< "$config"
    [[ ${#cfg[@]} -eq 3 ]]
    data=${cfg[0]}
    image=${cfg[1]}
    container=${cfg[2]}
    repo=ghcr.io/snak84/yabooks-downloader
    [[ "$image" == "$repo:"* ]] || { echo "Unexpected image repository: $image" >&2; return 1; }
    [[ "$data" == /* && -f "$data/yabooks.sqlite3" ]] || { echo "Existing database not found: $data" >&2; return 1; }
    old_data=$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/data"}}{{.Source}}{{end}}{{end}}' "$container")
    [[ "$old_data" == "$data" ]] || { echo "The existing and configured /data paths differ. Refusing to update." >&2; return 1; }
    old=$(docker inspect --format '{{.Config.Image}}' "$container")

    echo "== Pull image before stopping the service =="
    docker compose pull yabooks
    echo "== Stop service and back up SQLite =="
    docker compose stop yabooks
    # SQLite backup includes committed WAL data, even if a checkpoint was incomplete.
    # Until a successful health check, neither earlier backups nor images are removed.
    if ! backup=$(python3 - "$data" <<'PY'
import os,sqlite3,sys,tempfile
from pathlib import Path
from datetime import datetime
root=Path(sys.argv[1])
fd,tmp=tempfile.mkstemp(prefix=".yabooks-backup-",dir=root)
os.close(fd)
temp=Path(tmp)
try:
    with sqlite3.connect((root/"yabooks.sqlite3").as_uri()+"?mode=ro",uri=True) as src:
        with sqlite3.connect(temp) as dst:
            src.backup(dst)
            if dst.execute("PRAGMA quick_check").fetchone()!=("ok",):
                raise RuntimeError("Backup integrity check failed")
    with temp.open("rb") as f:
        os.fsync(f.fileno())
    target=root/("yabooks.sqlite3.pre-"+datetime.now().strftime("%Y%m%d-%H%M%S-%f")+".bak")
    os.chmod(temp,0o600)
    os.replace(temp,target)
    print(target)
finally:
    temp.unlink(missing_ok=True)
PY
    ); then
        echo "Backup failed. Restarting the previous container without migration." >&2
        docker start "$container" || true
        return 1
    fi
    echo "Backup: $backup"
    echo "== Start new version =="
    if ! docker compose up -d --no-build --wait --wait-timeout 180 yabooks; then
        echo "Startup failed. Backup and old images kept. No automatic rollback after possible schema migration." >&2
        return 1
    fi
    current=$(docker inspect --format '{{.Config.Image}}' "$container")
    [[ "$current" == "$image" ]] || { echo "Unexpected running image. Cleanup skipped." >&2; return 1; }
    [[ "$(docker inspect --format '{{.Image}}' "$container")" == "$(docker image inspect --format '{{.Id}}' "$image")" ]] || { echo "Image ID mismatch. Cleanup skipped." >&2; return 1; }
    docker compose exec -T yabooks python -c '
import json,sys,urllib.request
with urllib.request.urlopen("http://127.0.0.1:8788/api/v1/health",timeout=5) as r:
    d=json.load(r)
if d.get("status")!="ok" or d.get("database")!="ready" or d.get("version")!=sys.argv[1]:
    sys.exit("Health/version verification failed")
print("Healthy version:",d["version"])
' "${image##*:}"
    echo "== Clean previous YaBooks backups and unused version tags =="
    find "$data" -maxdepth 1 -type f -name 'yabooks.sqlite3.pre-*.bak' ! -path "$backup" -print -delete
    local images candidate users
    images=$(docker image ls "$repo" --format '{{.Repository}}:{{.Tag}}')
    while IFS= read -r candidate; do
        [[ "$candidate" == "$repo:"* && "$candidate" != "$current" && "$candidate" != "$repo:<none>" ]] || continue
        users=$(docker ps -aq --filter "ancestor=$candidate")
        if [[ -z "$users" ]]; then
            docker image rm "$candidate" || echo "Image retained: $candidate" >&2
        fi
    done <<< "$images"
    docker compose ps
    echo "Update complete. Latest database backup: $backup"
    echo "Previous image tag: $old (may need to be pulled again for rollback)."
}
main "$@"
