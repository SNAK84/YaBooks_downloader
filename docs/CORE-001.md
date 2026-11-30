# CORE-001 — серверный каркас 2.0.0-alpha.1

Ветка v2. Существующий CLI не изменён. Этот контейнер содержит только новые модули server; не включает исходный движок, FFmpeg, токены или реальные загрузки. Название этапа обозначает начало рефакторинга, а не завершение переноса движка.

## TrueNAS: установка готового образа

Выполнять в каталоге, где разрешено хранить исходники. Не использовать существующий каталог рабочего CLI.

```sh
mkdir -p /mnt/NVME/YaBooks/data
chown 568:568 /mnt/NVME/YaBooks/data
chmod 750 /mnt/NVME/YaBooks/data
git clone --branch v2 --single-branch https://github.com/SNAK84/YaBooks_downloader.git /mnt/NVME/YaBooks/source
cd /mnt/NVME/YaBooks/source
docker compose pull
YABOOKS_BIND_IP=192.168.13.10 docker compose up -d --no-build
docker compose ps
curl -fsS http://192.168.13.10:8788/api/v1/health
```

Образ содержит только новый серверный каркас. Если GHCR требует авторизацию, владелец пакета может изменить его видимость на public в настройках пакета GitHub. Для локальной сборки используйте `docker compose -f compose.yaml -f compose.build.yaml build` и затем `docker compose up -d --no-build` с нужным YABOOKS_BIND_IP. Резервный архив образа публикуется в артефактах CI (amd64).

Адрес 192.168.13.10 — пример для текущего NAS; замените при необходимости. По умолчанию Compose слушает только loopback. Порт 8788 должен быть свободен. Не публикуйте через WAN: пока нет авторизации. Сохраняйте каталог data при обновлениях.

Ожидается JSON: {"status":"ok","version":"2.0.0-alpha.1","database":"ready"}.

Веб: http://192.168.13.10:8788/ . Swagger: /docs .

Проверить сохранение SQLite после перезапуска, статус health, отсутствие root (docker compose exec yabooks id). При проблемах: docker compose logs --tail=100.

Остановить: docker compose down (без -v). Не удалять data.

## Автоматические тесты

```sh
python3 -m venv .venv-server
.venv-server/bin/pip install -r requirements-server-test.txt
.venv-server/bin/python -m unittest discover -s tests -p test_server.py -v
```

## Ограничения

- Нет загрузчика, очереди, авторизации, поиска и BookOrbit.
- Не монтировать каталог BookOrbit на этом этапе.
- Зависимости пока ограничены диапазонами, не lock-файлом; перед релизом закрепить версии и проверить уязвимости.
- В исходных репозиториях GitHub не указывает лицензию; разрешение на перераспространение унаследованного кода необходимо выяснить до включения в публикуемый образ.
- Использовать только разрешённые к экспорту материалы, без обхода ограничений доступа.
