"""Авторизация"""
import os
import tempfile
from getpass import getpass
from pathlib import Path
from typing import Optional
from rich.console import Console

from src.config import HEADERS, BASE_URL

console = Console()


def token_path() -> Path:
    return Path.home() / ".config" / "yabooks" / "token.txt"


def save_token(token: str) -> None:
    path = token_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "posix":
        path.parent.chmod(0o700)
    fd, name = tempfile.mkstemp(prefix=".token-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(token)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def get_auth_token(force: bool = False) -> str:
    path = token_path()
    if not force and path.is_file():
        if os.name == "posix":
            path.chmod(0o600)
        token = path.read_text(encoding="utf-8").strip()
        if token:
            return token

    console.print("[yellow]Требуется авторизация[/yellow]")
    use_gui = os.name == "nt" or bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    token = run_auth_webview() if use_gui else None
    if not token:
        token = getpass("Введите auth-token вручную: ").strip()
    if not token:
        raise ValueError("Пустой токен")
    save_token(token)
    console.print("[green]Токен сохранён локально[/green]")
    return token


def run_auth_webview() -> Optional[str]:
    """Запуск окна авторизации для получения токена"""
    try:
        import urllib.parse
        import webview

        def on_loaded(window):
            if "yx4483e97bab6e486a9822973109a14d05.oauth.yandex.ru" in urllib.parse.urlparse(window.get_current_url()).netloc:
                url = urllib.parse.urlparse(window.get_current_url())
                try:
                    window.auth_token = urllib.parse.parse_qs(url.fragment)['access_token'][0]
                    window.destroy()
                except:
                    pass

        window = webview.create_window(
            'Вход в аккаунт для получения токена',
            'https://oauth.yandex.ru/authorize?response_type=token&client_id=4483e97bab6e486a9822973109a14d05'
        )
        window.events.loaded += on_loaded
        window.auth_token = None
        webview.start()
        return window.auth_token
    except ImportError:
        console.print("[yellow]pywebview не установлен. Установите: pip install pywebview[/yellow]")
        return None
    except Exception as e:
        console.print(f"[red]Ошибка окна авторизации: {e}[/red]")
        return None