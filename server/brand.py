"""Public display brand, deliberately separate from persistent service identifiers."""
from pathlib import Path

NAME = "Nyxor BookFetch"
SHORT_NAME = "BookFetch"
PUBLISHER = "NyxorLabs"
TAGLINE = "Find. Download. Deliver."
ICON = Path(__file__).with_name("bookfetch.svg").read_text(encoding="utf-8")
