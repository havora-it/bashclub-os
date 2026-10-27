#!/bin/sh
# Renderer für packages/branding/build-theme.sh: Rolle → Variante von
# wallpaper.py („Prompt“), SVG → PNG (rsvg-convert) → JPEG (netpbm).
#   theme-render.sh <rolle> <breite> <höhe> <ziel.jpg>
# JPEG mit Qualität 90 ohne Farbunterabtastung: Die Körnung aus wallpaper.py
# bleibt erhalten und verhindert Streifen in den Verläufen.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
case $1 in
wallpaper) variant=desktop ;;
wallpaper-dark) exit 0 ;; # Prompt ist schon dunkel: keine eigene Fassung
lockscreen | login | login-nologo) variant=$1 ;;
*) echo "unbekannte Rolle: $1" >&2; exit 1 ;;
esac
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
python3 "$here/wallpaper.py" "$variant" "$2" "$3" >"$tmp/b.svg"
rsvg-convert "$tmp/b.svg" -o "$tmp/b.png"
pngtopnm "$tmp/b.png" | pnmtojpeg --quality=90 --sample=1x1 --dct=float --optimize >"$4"
