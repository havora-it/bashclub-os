#!/usr/bin/env python3
"""Hintergrundbild „Prompt“ (bashclub-Desktop-Theme) als SVG erzeugen.

  python3 iso/branding/wallpaper.py <variante> <breite> <höhe> > bild.svg
  rsvg-convert bild.svg -o bild.png

Varianten:
  desktop        Schreibtisch: Glut kräftig, Logo oben links
  lockscreen     Sperrbildschirm: ruhiger (Glut schwächer), Logo oben links
  login          Anmeldebildschirm: wie lockscreen
  login-nologo   wie login, ohne Logo (für Anmeldeprogramme mit eigenem Logo)

Die Szene ist auf 1280×720 entworfen (Referenzrahmen). Andere
Seitenverhältnisse schneiden nichts ab und strecken nichts: Der Rahmen wird so
skaliert, dass er ganz hineinpasst, bei breiteren Formaten (21:9) mittig, bei
höheren (16:10, 4:3) unten bündig; der Grund läuft über den Rahmen hinaus
weiter. Das Logo hängt an der echten Bildecke oben links (unten liegt bei
Dash to Panel die Leiste). Nur Python aus der
Standardbibliothek, gerendert wird mit rsvg-convert (librsvg).
"""

import sys
from pathlib import Path

REF_W, REF_H = 1280, 720
LOGO = Path(__file__).resolve().parent / "bashclub-logo-horizontal-dark.svg"

VARIANTS = {
    # Deckkraft der Glut (Mitte, Ring bei 45 %) und ob das Logo dazukommt
    "desktop": dict(glow=(0.55, 0.15), logo=True),
    "lockscreen": dict(glow=(0.28, 0.07), logo=True),
    "login": dict(glow=(0.28, 0.07), logo=True),
    "login-nologo": dict(glow=(0.28, 0.07), logo=False),
}


def frame(width, height):
    """Skalierung und Lage des Referenzrahmens im Bild."""
    s = min(width / REF_W, height / REF_H)
    x0 = (width - REF_W * s) / 2      # breiter: mittig
    y0 = height - REF_H * s           # höher: unten bündig, mehr Himmel
    return s, x0, y0


def logo_svg(width, height):
    """bashclub-Logo (Text schon als Pfade) oben links an der Bildecke."""
    src = LOGO.read_text()
    inner = src[src.index(">", src.index("<svg")) + 1:src.rindex("</svg>")]
    h = height * 0.075
    w = h * 854 / 280
    m = height * 0.03
    return (f'<svg x="{m:.1f}" y="{m:.1f}" width="{w:.1f}" height="{h:.1f}" '
            f'viewBox="0 0 854 280" opacity="0.92">{inner}</svg>')


def scene(variant, width, height):
    v = VARIANTS[variant]
    s, x0, y0 = frame(width, height)
    # Ausdehnung des ganzen Bildes in Koordinaten des Referenzrahmens
    left, top = -x0 / s, -y0 / s
    right, bottom = left + width / s, top + height / s
    g0, g1 = v["glow"]
    parts = [f'''<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">
<defs>
  <radialGradient id="ground" gradientUnits="userSpaceOnUse" cx="0" cy="0" r="1"
      gradientTransform="translate(870.4 324) scale({0.85 * REF_W} {0.85 * REF_H})">
    <stop offset="0" stop-color="#3B3E44"/><stop offset="0.55" stop-color="#26282D"/><stop offset="1" stop-color="#15161A"/>
  </radialGradient>
  <radialGradient id="cool" gradientUnits="userSpaceOnUse" cx="0" cy="0" r="1"
      gradientTransform="translate({left + 60:.1f} {top + 20:.1f}) scale(760 520)">
    <stop offset="0" stop-color="#4A6FA5" stop-opacity="0.22"/><stop offset="1" stop-color="#4A6FA5" stop-opacity="0"/>
  </radialGradient>
  <radialGradient id="glow" gradientUnits="userSpaceOnUse" cx="860" cy="360" r="380">
    <stop offset="0" stop-color="#F07D1A" stop-opacity="{g0}"/>
    <stop offset="0.45" stop-color="#F07D1A" stop-opacity="{g1}"/>
    <stop offset="1" stop-color="#F07D1A" stop-opacity="0"/>
  </radialGradient>
  <linearGradient id="chev" gradientUnits="userSpaceOnUse" x1="700" y1="180" x2="980" y2="540">
    <stop offset="0" stop-color="#FFB067"/><stop offset="1" stop-color="#E5650F"/>
  </linearGradient>
  <linearGradient id="under" gradientUnits="userSpaceOnUse" x1="1010" y1="0" x2="1180" y2="0">
    <stop offset="0" stop-color="#FFFFFF"/><stop offset="1" stop-color="#B8BBC0"/>
  </linearGradient>
  <filter id="shadow" x="-30%" y="-30%" width="160%" height="160%">
    <feGaussianBlur stdDeviation="22"/>
  </filter>
  <!-- Körnung gegen Streifen in den Verläufen (8 bit): mittelwertfreies
       Rauschen je Pixel, zur Szene addiert -->
  <filter id="grain" filterUnits="userSpaceOnUse" x="0" y="0" width="{width}" height="{height}"
      color-interpolation-filters="sRGB">
    <feTurbulence type="fractalNoise" baseFrequency="0.4" numOctaves="2" seed="7" result="noise"/>
    <feColorMatrix in="noise" type="matrix" result="mono"
        values="0.33 0.33 0.33 0 0  0.33 0.33 0.33 0 0  0.33 0.33 0.33 0 0  0 0 0 0 1"/>
    <feComposite in="SourceGraphic" in2="mono" operator="arithmetic" k1="0" k2="1" k3="0.1" k4="-0.05"/>
  </filter>
</defs>
<g filter="url(#grain)"><g transform="translate({x0:.2f} {y0:.2f}) scale({s:.5f})">
  <rect x="{left:.1f}" y="{top:.1f}" width="{right - left:.1f}" height="{bottom - top:.1f}" fill="url(#ground)"/>
  <rect x="{left:.1f}" y="{top:.1f}" width="{right - left:.1f}" height="{bottom - top:.1f}" fill="url(#cool)"/>
  <circle cx="860" cy="360" r="380" fill="url(#glow)"/>
  <g filter="url(#shadow)" opacity="0.35" transform="translate(10 18)">
    <path d="M720 190 L960 360 L720 530" fill="none" stroke="#000" stroke-width="64" stroke-linecap="round" stroke-linejoin="round"/>
    <path d="M1010 540 H1180" stroke="#000" stroke-width="64" stroke-linecap="round"/>
  </g>
  <path d="M720 190 L960 360 L720 530" fill="none" stroke="url(#chev)" stroke-width="64" stroke-linecap="round" stroke-linejoin="round"/>
  <path d="M1010 540 H1180" stroke="url(#under)" stroke-width="64" stroke-linecap="round" opacity="0.9"/>
</g></g>
''']
    if v["logo"]:
        parts.append(logo_svg(width, height))
    parts.append("</svg>\n")
    return "".join(parts)


if __name__ == "__main__":
    if len(sys.argv) != 4 or sys.argv[1] not in VARIANTS:
        sys.exit(f"Aufruf: wallpaper.py {{{'|'.join(VARIANTS)}}} <breite> <höhe>")
    sys.stdout.write(scene(sys.argv[1], int(sys.argv[2]), int(sys.argv[3])))
