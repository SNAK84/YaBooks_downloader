"""Local, interactive administrator initialization/reset."""
import getpass
import os
import sys
from pathlib import Path

from server.app import initialize
from server.auth import set_password, PASSWORD_DESCRIPTION


def main():
    if sys.argv[1:] != ["set-password"] or not sys.stdin.isatty():
        raise SystemExit("Usage (interactive TTY): python -m server.admin set-password")
    path = Path(os.environ.get("YABOOKS_DATA_DIR", "/data")) / "yabooks.sqlite3"
    first = getpass.getpass("New admin password ("+PASSWORD_DESCRIPTION+"): ")
    second = getpass.getpass("Repeat password: ")
    if first != second:
        raise SystemExit("Passwords do not match")
    try:
        initialize(path)
        set_password(path, first)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    print("Administrator password saved; previous sessions revoked.")


if __name__ == "__main__":
    main()
