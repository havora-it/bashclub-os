"""Konsolenschrift passend zur Auflösung: Bei hoher Auflösung ist die
Standardschrift (8×16) winzig. Gewählt wird die größte Terminus-Schrift,
bei der der Assistent (100 Spalten, 28 Zeilen) noch passt; im Live-System
notfalls verdoppelt (setfont -d), im installierten System per
console-setup (ohne Verdoppeln, höchstens 16×32)."""

from pathlib import Path

# Terminus-Größen aus console-setup-linux (Breite, Höhe)
SIZES = ((16, 32), (14, 28), (12, 24), (11, 22), (10, 20), (8, 16))
COLUMNS, ROWS = 100, 28
FRAMEBUFFER = Path("/sys/class/graphics/fb0/virtual_size")


def resolution(path=FRAMEBUFFER):
    """(Breite, Höhe) in Pixeln oder None (kein Framebuffer, z. B. seriell)."""
    try:
        width, height = path.read_text().strip().split(",")
        return int(width), int(height)
    except (OSError, ValueError):
        return None


def choose(width, height, double=True):
    """(Breite, Höhe, Faktor) der Schrift; Standard 8×16, wenn nichts Größeres passt."""
    candidates = [(w * s, h * s, w, h, s) for s in ((1, 2) if double else (1,)) for w, h in SIZES]
    candidates.sort(key=lambda c: (-c[1], c[4]))          # größte Zeichen zuerst, unverdoppelt bevorzugt
    for cell_w, cell_h, w, h, scale in candidates:
        if width // cell_w >= COLUMNS and height // cell_h >= ROWS:
            return w, h, scale
    return 8, 16, 1


def setfont_args(path=FRAMEBUFFER):
    """Argumente für setfont im Live-System."""
    found = resolution(path)
    w, h, scale = choose(*found) if found else (8, 16, 1)
    return [f"/usr/share/consolefonts/Uni2-Terminus{h}x{w}.psf.gz", *(["-d"] if scale == 2 else [])]


def fontsize(path=FRAMEBUFFER):
    """FONTSIZE für /etc/default/console-setup (Breite×Höhe)."""
    found = resolution(path)
    w, h, _scale = choose(*found, double=False) if found else (8, 16, 1)
    return f"{w}x{h}"
