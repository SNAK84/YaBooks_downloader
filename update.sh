#!/usr/bin/env bash
# Update an existing YaBooks installation. Never prune unrelated Docker objects.
set -Eeuo pipefail

main() {
    cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
    for cmd in git docker python3 flock; do
        command -v "$cmd" >/dev/null || { echo "Required: $cmd" >&2; return 1; }
    done
    local lock config data image container old_data repo current old old_id new_id backup state pending was_running
    lock=$(git rev-parse --git-path yabooks-update.lock)
    exec 9>"$lock"
    flock -n 9 || { echo "Another YaBooks update is running." >&2; return 1; }

    echo "== Fetch update =="
    git pull --ff-only
    # This script is parsed before git pull. For the first DEPLOY-001 upgrade,
    # use git pull --ff-only && bash update.sh (see README).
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
    old_id=$(docker inspect --format '{{.Image}}' "$container")
    was_running=$(docker inspect --format '{{.State.Running}}' "$container")
    [[ "$old" == "$repo:"* ]] || { echo "Unexpected previous image: $old" >&2; return 1; }
    pending=$(python3 scripts/update_state.py inspect "$data")

    echo "== Pull image before stopping the service =="
    docker compose pull yabooks
    new_id=$(docker image inspect --format '{{.Id}}' "$image")
    echo "== Stop service and preserve recovery point =="
    docker compose stop yabooks
    # Keep the first pre-migration backup on a failed update and on retries.
    # Do not restart a potentially migrated database using an older image.
    if ! state=$(python3 scripts/update_state.py prepare "$data" "$old" "$old_id" "$image" "$new_id"); then
        echo "Recovery point could not be prepared. No new container started." >&2
        if [[ "$pending" != pending && "$was_running" == true ]]; then
            docker start "$container" || true
        fi
        return 1
    fi
    local -a recovery
    mapfile -t recovery <<< "$state"
    [[ ${#recovery[@]} -eq 3 ]]
    backup=${recovery[0]}
    local previous_image previous_id
    previous_image=${recovery[1]}
    previous_id=${recovery[2]}
    echo "Backup: $backup"
    echo "Recovery image: $previous_image ($previous_id)"
    echo "Recovery journal: $data/.yabooks-update.json"
    echo "== Start new version =="
    if ! docker compose up -d --no-build --wait --wait-timeout 180 yabooks; then
        echo "Startup failed. Original backup and old images kept. No automatic rollback after possible schema migration." >&2
        echo "Retry after fixing the startup issue; the original recovery point will be reused." >&2
        return 1
    fi
    current=$(docker inspect --format '{{.Config.Image}}' "$container")
    [[ "$current" == "$image" ]] || { echo "Unexpected running image. Cleanup skipped." >&2; return 1; }
    [[ "$(docker inspect --format '{{.Image}}' "$container")" == "$new_id" && "$(docker image inspect --format '{{.Id}}' "$image")" == "$new_id" ]] || { echo "Image ID mismatch. Cleanup skipped." >&2; return 1; }
    docker compose exec -T yabooks python -c '
import json,sys,urllib.request
with urllib.request.urlopen("http://127.0.0.1:8788/api/v1/health",timeout=5) as r:
    d=json.load(r)
if d.get("status")!="ok" or d.get("database")!="ready" or d.get("version")!=sys.argv[1]:
    sys.exit("Health/version verification failed")
print("Healthy version:",d["version"])
' "${image##*:}"
    python3 scripts/update_state.py complete "$data" "$new_id" >/dev/null
    echo "== Clean previous YaBooks backups and unused version tags =="
    find "$data" -maxdepth 1 -type f -name 'yabooks.sqlite3.pre-*.bak' ! -name "${backup##*/}" -print -delete
    local images candidate users
    images=$(docker image ls "$repo" --format '{{.Repository}}:{{.Tag}}')
    while IFS= read -r candidate; do
        [[ "$candidate" == "$repo:"* && "$candidate" != "$current" && "$candidate" != "$repo:<none>" && "$candidate" != "$previous_image" ]] || continue
        # Retain exactly the preceding recovery version, even if its tag was moved.
        if [[ "$(docker image inspect --format '{{.Id}}' "$candidate")" == "$previous_id" ]]; then continue; fi
        users=$(docker ps -aq --filter "ancestor=$candidate")
        if [[ -z "$users" ]]; then
            docker image rm "$candidate" || echo "Image retained: $candidate" >&2
        fi
    done <<< "$images"
    docker compose ps
    echo "Update complete. Latest database backup: $backup"
    echo "Recovery image retained: $previous_image ($previous_id)."
    echo "Recovery instructions: docs/DEPLOY-001.md"
}
main "$@"
