# AUTH-001 — 2.0.0-alpha.2

Local admin authentication. Password setup/reset is terminal-only. No default password. PBKDF2-SHA256 600000 rounds with random salt, opaque hashed sessions with fixed seven-day expiry, global five failed attempts per minute, HttpOnly SameSite=Strict cookie. HTTPS mode sets Secure. Login and logout accept JSON only. Health public, info and dashboard authenticated. Swagger temporarily disabled. No download engine.

## Upgrade TrueNAS

```sh
cd /mnt/NVME/YaBooks/source
git pull --ff-only
docker compose pull
docker compose stop
cp -a /mnt/NVME/YaBooks/data/yabooks.sqlite3 /mnt/NVME/YaBooks/data/yabooks.sqlite3.alpha1.bak
YABOOKS_BIND_IP=192.168.13.10 docker compose up -d --no-build
docker compose exec yabooks python -m server.admin set-password
```

Use a unique password 12–128 characters. Open http://192.168.13.10:8788/ and log in as admin. Direct HTTP is for trusted LAN testing only. Do not use a real reused password or expose HTTP externally. For NPM HTTPS-only use YABOOKS_SECURE_COOKIE=1 and restrict backend access to the proxy; direct HTTP login will no longer work. Persist deployment env in local untracked .env as needed. Reset password via same command, invalidates all sessions. Backup v1 before migration; older images cannot open v2 schema; stop service and restore backup before rollback. No BookOrbit mount yet. License question on inherited code remains unresolved.
