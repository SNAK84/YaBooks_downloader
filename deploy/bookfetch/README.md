# Nyxor BookFetch

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="server/bookfetch-logo-dark.svg">
  <img alt="BookFetch by NyxorLabs" src="server/bookfetch-logo-light.svg" width="560">
</picture>

**Find. Download. Deliver.**

Self-hosted server for organizing authorized book downloads and exporting EPUB, CBZ and audio results to your own storage. Includes a web interface, queue, pause/resume, OPDS browsing and configurable export paths. Not affiliated with Yandex or Bookmate.

**Local release candidate source tree — not a public release.** See SOURCE-MANIFEST.json for the original revision and file hashes. The historical CLI is deliberately excluded. Distribution rights and provider authorization remain to be confirmed before standalone publication. The MIT notice for the attributed search contribution is retained in server/LICENSE-yandex-book-api.txt. Historical provenance: Rennats/YaBooks_downloader and kettle017/RU_Bookmate_downloader.

## Local development

Install Python 3.13, FFmpeg and the server test dependencies. Initialize a local Git repository and track the candidate files before running the isolated test (it uses git ls-files).

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-server-test.txt
.venv/bin/python scripts/check_server_boundary.py
docker compose build
```

Deployment: see [migration instructions](docs/MIGRATION.md), [TrueNAS template](deploy/truenas.yaml) and [update recovery](docs/DEPLOY-001.md). Do not use the target image reference until a build has been tested and published. For a fresh Compose installation configure .env locally from .env.example, create writable host storage, and run docker compose up -d --no-build. Setup code: docker compose exec bookfetch python -m server.admin setup-code.

## Русский

BookFetch — сервер для разрешённых загрузок книг, аудиокниг и комиксов. Старые внутренние имена YABOOKS_*, yabooks.sqlite3 и cookie сохранены для совместимости. Подготовка отдельного репозитория не является подтверждением права на распространение кода или материалов. До публикации образа не переключайте действующий сервер. Инструкция переноса — docs/MIGRATION.md.
