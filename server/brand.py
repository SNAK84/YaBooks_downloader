"""Public display brand, deliberately separate from persistent service identifiers."""
from pathlib import Path

NAME = "Nyxor BookFetch"
SHORT_NAME = "BookFetch"
PUBLISHER = "NyxorLabs"
TAGLINE = "Find. Download. Deliver."
ICON = Path(__file__).with_name("bookfetch.svg").read_text(encoding="utf-8")

LOGOS = {
    theme: Path(__file__).with_name(f"bookfetch-logo-{theme}.svg").read_text(encoding="utf-8")
    for theme in ("light", "dark")
}

def lockup():
    return '<img src="/favicon.svg" width="44" height="44" alt=""><span class="brandword">Book<span class="brandfetch">Fetch</span><small>by NyxorLabs</small></span>'
