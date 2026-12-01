"""Shared workspace header and navigation for all application views."""
from html import escape

NAV_ITEMS = (
    ("yandex", "＋", "Добавить книги"),
    ("search", "⌕", "Каталоги OPDS"),
    ("downloads", "⇩", "Очередь"),
    ("history", "▤", "Мои загрузки"),
    ("users", "♙", "Пользователи"),
    ("settings", "⚙", "Настройки"),
)


def workspace_start(active=None):
    standalone=active=="users"
    title="Пользователи" if standalone else "Добавить книги"
    description="Управление локальными аккаунтами и сеансами." if standalone else "Выберите произведение и формат."
    parts=[f'<div class="workspace"><div class="toolbar"><div><h2 id="pagetitle">{escape(title)}</h2><p id="pagedesc" class="muted">{escape(description)}</p></div><details class="accountmenu"><summary id="accountname">Аккаунт</summary><a href="/api/v1/health">Состояние API</a> <button id="logout" type="button">Выйти</button></details></div>',
           '<div class="layout"><nav aria-label="Разделы"><small class="navlabel">БИБЛИОТЕКА</small>']
    for key, icon, label in NAV_ITEMS:
        if key=="users":
            parts.append('<small class="navlabel">УПРАВЛЕНИЕ</small>')
            attrs='aria-current="page"' if standalone else 'hidden'
            parts.append(f'<a id="userslink" href="/users" {attrs}><span aria-hidden="true">{icon}</span> {label}</a>')
        elif standalone:
            parts.append(f'<a href="/#{key}"><span aria-hidden="true">{icon}</span> {label}</a>')
        else:
            parts.append(f'<button type="button" data-tab="{key}"><span aria-hidden="true">{icon}</span> {label}</button>')
    parts.append('</nav>')
    return "\n".join(parts)+"\n"
