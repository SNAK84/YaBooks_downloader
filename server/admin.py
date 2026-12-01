"""Local, interactive administrator initialization/reset."""
import getpass
import os
import sys
from pathlib import Path

from server.app import initialize
from server.auth import set_password, PASSWORD_DESCRIPTION, issue_setup_code


def main():
    path = Path(os.environ.get("YABOOKS_DATA_DIR", "/data")) / "yabooks.sqlite3"
    if sys.argv[1:] == ["setup-code"]:
        if not sys.stdout.isatty():
            raise SystemExit("Use an interactive terminal to obtain the setup code.")
        initialize(path)
        try:
            code=issue_setup_code(path)
        except ValueError:
            raise SystemExit("Administrator already exists. Use web password change or set-password.") from None
        print("One-time setup code (15 minutes):",code)
        return
    if sys.argv[1:] != ["set-password"] or not sys.stdin.isatty():
        raise SystemExit("Usage (interactive TTY): python -m server.admin setup-code | set-password")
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
