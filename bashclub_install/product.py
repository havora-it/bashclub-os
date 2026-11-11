"""Name und Branding des Produkts aus product.env (einzige Quelle, docs/umbenennung.md).

Liegt im Repo neben bashclub_install/, auf der ISO unter
/usr/share/bashclub-install/product.env. Ein abgeleitetes Produkt legt beim
ISO-Bau eine eigene Datei darüber (PRODUCT_ENV); auf der ISO steht dann
beides hintereinander, spätere Zuweisungen gelten – wie beim Einlesen mit
der Shell.
"""

import shlex
from pathlib import Path

ENV = Path(__file__).resolve().parent.parent / "product.env"


def read(path):
    """KEY="wert"-Zeilen → dict; spätere Zuweisungen überschreiben frühere."""
    values = {}
    for line in Path(path).read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            values[key] = (shlex.split(value) or [""])[0]
    return values


def _text(value, name):
    """Text mit \\n als Zeilentrenner und @PRODUCT_NAME@ als Platzhalter."""
    return value.replace("\\n", "\n").replace("@PRODUCT_NAME@", name)


def palette(value):
    """CONSOLE_PALETTE "0=2a2c30 3=f07d1a" → [("0", "2a2c30"), ("3", "f07d1a")];
    ValueError bei Index außerhalb 0–F oder Farbe nicht rrggbb."""
    result = []
    for item in value.split():
        index, _, color = item.partition("=")
        if len(index) != 1 or index.upper() not in "0123456789ABCDEF" or len(color) != 6 \
                or any(c not in "0123456789abcdefABCDEF" for c in color):
            raise ValueError(f"CONSOLE_PALETTE: {item} ist nicht <index>=<rrggbb>")
        result.append((index.upper(), color.lower()))
    return result


_values = read(ENV)
NAME = _values["PRODUCT_NAME"]
TAGLINE = _values.get("PRODUCT_TAGLINE", "")
SLUG = _values["PRODUCT_SLUG"]
VOLUME = _values["PRODUCT_VOLUME"]
# Metapaket der Basis; ältere product.env ohne BASE_SLUG: wie PRODUCT_SLUG
BASE_SLUG = _values.get("BASE_SLUG") or SLUG
ZBM_PACKAGE = _values["ZBM_PACKAGE"]
EXTRA_PACKAGES = _values.get("EXTRA_PACKAGES", "").split()
LOGO = _text(_values["INSTALLER_LOGO"], NAME)
BACKTITLE = _text(_values["INSTALLER_BACKTITLE"], NAME)
NEWT_COLORS = _values["INSTALLER_NEWT_COLORS"]
PALETTE = palette(_values["CONSOLE_PALETTE"])
# Wiederherstellung: Prüfzeichen des Ausdrucks, Clevis-Bindungen im System
RECOVERY_KEY_CHECK = _values.get("RECOVERY_KEY_CHECK", "havora-recovery")
RECOVERY_KEY_JWE = _values.get("RECOVERY_KEY_JWE", "").split()
