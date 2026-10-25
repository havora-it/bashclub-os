"""Name des Produkts aus product.env (einzige Quelle, docs/umbenennung.md).

Liegt im Repo neben bashclub_install/, auf der ISO unter
/usr/share/bashclub-install/product.env.
"""

import shlex
from pathlib import Path

ENV = Path(__file__).resolve().parent.parent / "product.env"


def _read(path):
    values = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            values[key] = (shlex.split(value) or [""])[0]
    return values


_values = _read(ENV)
NAME = _values["PRODUCT_NAME"]
TAGLINE = _values.get("PRODUCT_TAGLINE", "")
SLUG = _values["PRODUCT_SLUG"]
VOLUME = _values["PRODUCT_VOLUME"]
