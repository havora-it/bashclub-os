#!/bin/sh
# Gemeinsame Funktionen für die Maintainer-Skripte aller Branding-Pakete
# (bashclub-branding-default, havora-branding). Werden beim Paketbau anstelle
# der Zeile „#BRANDING#“ in preinst/postinst/postrm eingesetzt (wie
# #DEBHELPER#). Einzige Quelle: bashclub-os packages/branding/.
#
# /etc/issue: Diversion (Debians Fassung liegt dann in /etc/issue.debian).
# Ein Branding übernimmt sie von einem anderen bzw. von der lokalen Diversion
# der Prototyp-ISOs, ohne Dateien zu verschieben, und gibt sie beim Entfernen
# nur zurück, wenn sie noch ihm gehört. So ersetzen sich die Brandings
# gegenseitig (Provides/Conflicts/Replaces: bashclub-branding).
#
# Desktop-Theme: Eintrag in die update-alternatives-Gruppen von Debians
# desktop-base. Priorität 80 liegt über allen Einträgen von desktop-base
# (höchstens 70), im Automatikmodus gewinnt also unser Theme – auch wenn
# desktop-base erst später installiert wird, denn update-alternatives wählt
# dann wieder den höchsten Eintrag. Ohne desktop-base liefert das Paket die
# Verzeichnisse der Links selbst (/usr/share/images/desktop-base,
# /usr/share/wallpapers); GNOME findet die Bilder dann über den
# gschema-Override des Pakets (build-theme.sh).
#
# Gruppen wie in desktop-base (postinst, Debian 13):
#   desktop-theme              /usr/share/desktop-base/active-theme
#   desktop-background         /usr/share/images/desktop-base/desktop-background
#   desktop-background.xml     /usr/share/images/desktop-base/desktop-background.xml
#   desktop-lockscreen.xml     /usr/share/images/desktop-base/desktop-lockscreen.xml
#   desktop-plasma5-wallpaper  /usr/share/wallpapers/DebianTheme
#   desktop-login-background   /usr/share/images/desktop-base/login-background.svg
# GRUB (desktop-grub) bleibt außen vor: gebootet wird mit ZFSBootMenu.

branding_divert_issue() { # <paket>; preinst install/upgrade
	owner=$(dpkg-divert --listpackage /etc/issue)
	case $owner in
	"$1") ;;
	"") dpkg-divert --quiet --package "$1" --add --rename --divert /etc/issue.debian /etc/issue ;;
	*)
		if [ "$owner" = LOCAL ]; then
			dpkg-divert --quiet --local --remove --no-rename /etc/issue
		else
			dpkg-divert --quiet --package "$owner" --remove --no-rename /etc/issue
		fi
		dpkg-divert --quiet --package "$1" --add --no-rename --divert /etc/issue.debian /etc/issue
		;;
	esac
}

branding_undivert_issue() { # <paket>; postrm remove/purge/abort-install/disappear
	if [ "$(dpkg-divert --listpackage /etc/issue)" = "$1" ]; then
		dpkg-divert --quiet --package "$1" --remove --rename --divert /etc/issue.debian /etc/issue
	fi
}

desktop_theme_links() { # <theme>: Gruppe, Link und Ziel je Zeile
	d=/usr/share/desktop-base/$1-theme
	i=/usr/share/images/desktop-base
	cat <<LINKS
desktop-theme /usr/share/desktop-base/active-theme $d
desktop-background $i/desktop-background $d/wallpaper/contents/images/3840x2160.jpg
desktop-background.xml $i/desktop-background.xml $d/wallpaper/gnome-background.xml
desktop-lockscreen.xml $i/desktop-lockscreen.xml $d/lockscreen/gnome-background.xml
desktop-plasma5-wallpaper /usr/share/wallpapers/DebianTheme $d/wallpaper
desktop-login-background $i/login-background.svg $d/login/background.svg
LINKS
}

desktop_theme_install() { # <theme> <priorität>
	desktop_theme_links "$1" | while read -r name link target; do
		update-alternatives --quiet --install "$link" "$name" "$target" "$2"
	done
}

desktop_theme_remove() { # <theme>
	desktop_theme_links "$1" | while read -r name link target; do
		update-alternatives --quiet --remove "$name" "$target" || true
	done
}
