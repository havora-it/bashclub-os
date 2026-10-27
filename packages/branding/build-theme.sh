#!/bin/sh
# Desktop-Theme im Aufbau von Debians desktop-base erzeugen (Paketbau).
#   [THEME_LICENSE=…] build-theme.sh <paketwurzel> <theme> <anzeigename> <plymouth-theme> <renderer>
# <renderer> wird je Rolle und Größe aufgerufen:
#   <renderer> <rolle> <breite> <höhe> <ziel.jpg>
# Rollen: wallpaper, wallpaper-dark, lockscreen, login, login-nologo. Legt der
# Renderer für wallpaper-dark keine Datei an, gibt es keine dunkle Fassung.
#
# Ergebnis unter <paketwurzel>:
#   usr/share/desktop-base/<theme>-theme/
#     wallpaper/   metadata.json (KDE), gnome-background.xml, contents/images/WxH.jpg,
#                  ggf. gnome-background-dark.xml und contents/images_dark/WxH.jpg
#     lockscreen/  metadata.json, gnome-background.xml, contents/images/WxH.jpg
#     login/       background.svg, background-nologo.svg (Bild eingebettet;
#                  der Name .svg ist von desktop-base und SDDM vorgegeben)
#     plymouth  -> ../../plymouth/themes/<plymouth-theme>
#   usr/share/gnome-background-properties/<theme>.xml   Auswahl in GNOME
#   usr/share/wallpapers/<theme> -> Hintergrund für die Auswahl in KDE
#   usr/share/glib-2.0/schemas/20_<theme>.gschema.override
#   usr/share/images/desktop-base/   (leer, Ort der Alternativen-Links)
# Einzige Quelle: bashclub-os packages/branding/.
set -eu
: "${THEME_LICENSE:=GPL-3.0-or-later}"
root=$1 theme=$2 title=$3 plymouth=$4 render=$5
SIZES="3840x2160 3840x2400 5120x2160"
rel=usr/share/desktop-base/$theme-theme
d=$root/$rel
mkdir -p "$d/wallpaper/contents/images" "$d/lockscreen/contents/images" "$d/login" \
	"$root/usr/share/images/desktop-base" "$root/usr/share/wallpapers" \
	"$root/usr/share/gnome-background-properties" "$root/usr/share/glib-2.0/schemas"

metadata() { # <name> <id>
	cat <<J
{
    "KPlugin": {
        "Name": "$1",
        "Id": "$2",
        "License": "$THEME_LICENSE"
    }
}
J
}

gnome_xml() { # <verzeichnis> <bilder-unterordner>
	echo "<background>"
	echo "  <static>"
	echo "    <duration>8640000.0</duration>"
	echo "    <file>"
	for s in $SIZES; do
		echo "      <size width=\"${s%x*}\" height=\"${s#*x}\">/$rel/$1/contents/$2/$s.jpg</size>"
	done
	echo "    </file>"
	echo "  </static>"
	echo "</background>"
}

for s in $SIZES; do
	w=${s%x*} h=${s#*x}
	"$render" wallpaper "$w" "$h" "$d/wallpaper/contents/images/$s.jpg"
	mkdir -p "$d/wallpaper/contents/images_dark"
	"$render" wallpaper-dark "$w" "$h" "$d/wallpaper/contents/images_dark/$s.jpg"
	"$render" lockscreen "$w" "$h" "$d/lockscreen/contents/images/$s.jpg"
done
metadata "$title" "$theme" >"$d/wallpaper/metadata.json"
metadata "$title (Sperrbildschirm)" "${theme}-lockscreen" >"$d/lockscreen/metadata.json"
gnome_xml wallpaper images >"$d/wallpaper/gnome-background.xml"
gnome_xml lockscreen images >"$d/lockscreen/gnome-background.xml"
dark=
if [ -n "$(ls "$d/wallpaper/contents/images_dark")" ]; then
	gnome_xml wallpaper images_dark >"$d/wallpaper/gnome-background-dark.xml"
	dark=/$rel/wallpaper/gnome-background-dark.xml
else
	rmdir "$d/wallpaper/contents/images_dark"
fi

# Anmeldebildschirm: ein Bild 3840×2160, in ein SVG eingebettet (füllt jede
# Bildschirmgröße, ohne Verzerrung)
for v in login login-nologo; do
	tmp=$(mktemp --suffix=.jpg)
	"$render" "$v" 3840 2160 "$tmp"
	f=$d/login/background.svg
	[ "$v" = login ] || f=$d/login/background-nologo.svg
	{
		printf '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="3840" height="2160" viewBox="0 0 3840 2160">\n'
		printf '<image width="3840" height="2160" preserveAspectRatio="xMidYMid slice" xlink:href="data:image/jpeg;base64,'
		base64 -w0 "$tmp"
		printf '"/>\n</svg>\n'
	} >"$f"
	rm -f "$tmp"
done

ln -sfn "../../plymouth/themes/$plymouth" "$d/plymouth"
ln -sfn "../desktop-base/$theme-theme/wallpaper" "$root/usr/share/wallpapers/$theme"

# Auswahl in den GNOME-Einstellungen (Hintergrund), mit dunkler Fassung
{
	echo '<?xml version="1.0" encoding="UTF-8"?>'
	echo '<!DOCTYPE wallpapers SYSTEM "gnome-wp-list.dtd">'
	echo '<wallpapers>'
	echo '  <wallpaper deleted="false">'
	echo "    <name>$title</name>"
	echo "    <filename>/$rel/wallpaper/gnome-background.xml</filename>"
	[ -z "$dark" ] || echo "    <filename-dark>$dark</filename-dark>"
	echo '    <options>zoom</options>'
	echo '  </wallpaper>'
	echo '</wallpapers>'
} >"$root/usr/share/gnome-background-properties/$theme.xml"

# GNOME ohne desktop-base: dieselben Werte wie dessen Override
# (10_desktop-base), dazu die dunkle Fassung. Zeigt auf die Alternativen, damit
# update-alternatives auch hier gilt.
{
	echo "# $title: Hintergrund und Sperrbildschirm über die Alternativen von desktop-base"
	echo "[org.gnome.desktop.background]"
	echo "picture-options='zoom'"
	echo "picture-uri='file:///usr/share/images/desktop-base/desktop-background.xml'"
	echo "picture-uri-dark='file://${dark:-/usr/share/images/desktop-base/desktop-background.xml}'"
	echo
	echo "[org.gnome.desktop.screensaver]"
	echo "picture-options='zoom'"
	echo "picture-uri='file:///usr/share/images/desktop-base/desktop-lockscreen.xml'"
} >"$root/usr/share/glib-2.0/schemas/20_$theme.gschema.override"
