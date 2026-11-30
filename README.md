# YaBooks downloader

Форк [Rennats/YaBooks_downloader](https://github.com/Rennats/YaBooks_downloader) с дополнительными форматами аудиокниг, поддержкой запуска на Debian без графического окружения и улучшениями безопасности.

**Серверная версия 2.0.0-alpha.19 (ветка `v2`).** Главный раздел — Яндекс Книги; OPDS и BookOrbit являются дополнительными возможностями.

Для серверной установки используется один `compose.yaml`. Скопируйте `.env.example` в `.env`, настройте локальный адрес и пути, затем выполните `docker compose pull` и `docker compose up -d --no-build`. См. [инструкцию REFACTOR-001](docs/REFACTOR-001.md). Возможности CLI 1.0.0 ниже относятся к ветке `main`, а не к текущему веб-интерфейсу.

**Версия 1.0.0 (CLI):** доработки объединены в основную ветку `main`.

Используйте программу только для материалов, которые вы вправе экспортировать и сохранять отдельно от сервиса.

## Возможности

- Электронные книги — EPUB, комиксы — CBZ.
- Аудиокниги — отдельные главы M4A или MP3 либо единый M4B.
- Сохранение структуры по авторам и сериям.
- Метаданные отдельных глав: название главы и книги, автор, чтец, номер главы, год (если доступен), серия.
- Обложка JPEG 512×512 с сохранением пропорций и встроенная обложка в отдельных аудиофайлах, если исходная обложка доступна.
- Проверка полноты списка глав и читаемости аудиофайлов перед публикацией результата.
- Проверка TLS, скрытый ввод токена и локальное хранение учётных данных.

## Форматы аудиокниг

| Параметр | Формат | Описание |
| --- | --- | --- |
| `--m4a` | M4A | Отдельный файл на главу, копирование исходного AAC без повторного кодирования. |
| `--mp3` | MP3 | Отдельный файл на главу, перекодирование в MP3 128 кбит/с. |
| `--m4b` | M4B | Единый файл с разметкой глав, исходный режим проекта. |

Если формат не указан, при обработке аудиокниги появится интерактивное меню. По умолчанию в меню выбран M4A. Для M4A требуется исходный AAC; при другом кодеке программа сообщит об ошибке, а не станет незаметно перекодировать звук.

Параметры качества исходного аудио:

| Параметр | Описание |
| --- | --- |
| `--max_bitrate` | Максимальное доступное исходное качество. |
| `--min_bitrate` | Минимальное доступное исходное качество. |
| `--help`, `-h` | Краткая справка без авторизации. |

## Установка на Debian / Linux

Проверенная конфигурация: Debian 13.8 (Trixie), штатный Python 3.13.5, FFmpeg 7.1.5, Git 2.47.3. Для этой конфигурации не требуется устанавливать Python 3.14, UV, Qt или графическую оболочку.

### 1. Системные зависимости

```bash
sudo apt update
sudo apt install -y git python3 python3-venv ffmpeg ca-certificates
```

При работе от root выполните команды без `sudo`.

### 2. Получение кода

Перейдите в удобный каталог, например `/mnt/Source`, если он уже существует и доступен для записи:

```bash
git clone --branch main https://github.com/SNAK84/YaBooks_downloader.git
cd YaBooks_downloader
```

### 3. Виртуальное окружение

```bash
python3 -m venv .venv
.venv/bin/python -m pip install "httpx[http2]>=0.24.0,<1.0.0" aiofiles tenacity rich ebooklib lxml beautifulsoup4
```

Это минимальный набор для запуска без графического интерфейса.

### 4. Проверка

```bash
.venv/bin/python -m pip check
.venv/bin/python -m compileall -q YaBooks_downloader.py src/
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python YaBooks_downloader.py --help
```

### 5. Запуск

```bash
.venv/bin/python YaBooks_downloader.py
```

Команду можно выполнять напрямую из каталога проекта без активации виртуального окружения.

## Установка на Windows

Windows-инструкция основана на исходной документации. Работа доработанного варианта на Windows отдельно не проверялась.

1. Установите Python (в исходном проекте рекомендуется 3.14) и Git.
2. Установите [FFmpeg](https://ffmpeg.org/download.html), например через PowerShell: `winget install ffmpeg`.
3. Выполните в PowerShell:

```powershell
git clone --branch main https://github.com/SNAK84/YaBooks_downloader.git
cd YaBooks_downloader
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe YaBooks_downloader.py --help
.\.venv\Scripts\python.exe YaBooks_downloader.py
```

При желании можно использовать UV, как в исходной документации. Графическая авторизация зависит от доступности pywebview и его системных компонентов; ручной ввод не требует графического интерфейса.

## Авторизация и безопасность

При первом запуске без сохранённого токена программа запросит авторизацию. На сервере без графической оболочки ввод токена скрыт. Используйте только разрешённый сервисом способ получения учётных данных.

Токен сохраняется вне каталога проекта:

- Linux: `~/.config/yabooks/token.txt` (для root — `/root/.config/yabooks/token.txt`).
- Windows: `%USERPROFILE%\.config\yabooks\token.txt`.

На POSIX каталог создаётся с правами 700, файл токена — с правами 600. Старый `token.txt` в каталоге проекта автоматически не читается. Проверка сертификатов HTTPS включена; HTTP-клиент удаляет заголовок auth-token при запросах вне доверенного HTTPS API Bookmate.

Не публикуйте токены в GitHub, логах или чатах.

## Структура файлов

Результаты сохраняются в `MyBooks/` относительно рабочего каталога. Путь настраивается в `src/config.py` через `MYBOOKS_DIR`.

Пример отдельных глав:

```text
MyBooks/
└── Фамилия Имя/
    └── Название серии/
        └── 01 - Название книги/
            ├── 01.m4a
            ├── 02.m4a
            ├── 03.m4a
            └── cover.jpg
```

При выборе MP3 расширение файлов будет `.mp3`; в режиме M4B создаётся один файл книги. Книги без серии размещаются в каталоге автора. Готовые папки отдельных глав не перезаписываются; для совпадающих названий предусмотрена нумерация изданий. При неполном списке глав или ошибке обработки результат не публикуется как готовая книга.

## Обновление

Для установленной версии из ветки `main`:

```bash
git status --short
git pull --ff-only
```

Если репозиторий размещён на NFS и Git сообщает `detected dubious ownership`, сначала проверьте, что каталог и его содержимое доверенные. Для конкретного доверенного каталога можно добавить исключение (не отключайте проверку глобально для всех репозиториев):

```bash
git config --global --add safe.directory /mnt/Source/YaBooks_downloader
```

## Тестирование и ограничения

29 ноября 2026 года на Debian 13.8 успешно выполнены четыре автоматических теста с синтетическими аудиофайлами:

- Создание M4A и MP3, порядок глав, метаданные, встроенная обложка 512×512.
- Отклонение неполного списка и дубликатов глав.
- Защита существующего каталога от перезаписи.
- Обработка без обложки.

Также проверены синтаксис Python и вывод справки без авторизации. На Debian пользователь подтвердил создание аудиокниги из 27 отдельных глав M4A с обложками и успешный импорт в BookOrbit. MP3 проверен на синтетических файлах. Полный цикл обработки EPUB, CBZ, MP3 и M4B в обновлённой версии, а также запуск на Windows отдельно не проверены. Возобновление прерванной загрузки не реализовано.

## Благодарности

Исходная реализация: [Rennats/YaBooks_downloader](https://github.com/Rennats/YaBooks_downloader), основанная на [kettle017/RU_Bookmate_downloader](https://github.com/kettle017/RU_Bookmate_downloader).


### Yandex ID device authorization (optional)
Configure `YABOOKS_OAUTH_CLIENT_ID` and, if required, `YABOOKS_OAUTH_CLIENT_SECRET` in the local `.env` using a registered OAuth client that you control and that has the required service permissions. Keep `.env` private. In Settings → Yandex account, select browser sign-in, enter the displayed device code on the official Yandex page and confirm. No password or access token passes through the browser in this flow. Manual token entry remains available. Compatibility of a newly registered client with Yandex Books is not verified; ordinary Yandex ID scopes alone may not grant Books access. See `docs/AUTH-002.md`.
