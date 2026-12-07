#!/bin/sh
# Läuft im Container (siehe build.sh)
set -eu
suite=$1
case ${CHANNEL:-} in
testing | release) ;;
*) echo "CHANNEL muss testing oder release sein" >&2; exit 1 ;;
esac
# Name und Branding des Produkts (product.env, docs/umbenennung.md); ein
# abgeleitetes Produkt legt seine product.env darüber (PRODUCT_ENV in
# build.sh, hier /overlay): spätere Zuweisungen gelten, Pfade relativ zur
# jeweiligen Datei. Auf die ISO kommen beide hintereinander.
# shellcheck disable=SC1091
. /src/product.env
splash=/src/$ISO_SPLASH
if [ -n "${PRODUCT_ENV_FILE:-}" ]; then
	ISO_SPLASH=""
	# shellcheck disable=SC1090
	. "/overlay/$PRODUCT_ENV_FILE"
	[ -z "$ISO_SPLASH" ] || splash=/overlay/$ISO_SPLASH
fi
BASE_SLUG=${BASE_SLUG:-$PRODUCT_SLUG}
[ -f "$splash" ] || { echo "Splash $splash fehlt" >&2; exit 1; }
case $ACCENT_COLOR in
\#[0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F]) accent=$(echo "${ACCENT_COLOR#\#}" | tr 'A-F' 'a-f') ;;
*) echo "ACCENT_COLOR=$ACCENT_COLOR ist nicht #rrggbb" >&2; exit 1 ;;
esac
version=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' /src/bashclub_install/__init__.py)
apt-get update -qq
DEBIAN_FRONTEND=noninteractive apt-get install -qq -y live-build ca-certificates gpg gettext mtools dosfstools librsvg2-bin netpbm >/dev/null
# MokManager für den Hook 9100-mokmanager (nur entpackt, nicht installiert)
(cd /tmp && apt-get download -qq shim-helpers-amd64-signed && dpkg-deb -x shim-helpers-amd64-signed_*.deb /tmp/shim)
# Nur der bekannte bashclub-Schlüssel kommt auf die ISO
fingerprint=5626758A9F0CF7DC27AD2ADFA18CB1DF03D84EF3
gpg --show-keys --with-colons /src/keys/bashclub-archive-keyring.gpg 2>/dev/null | grep -q "^fpr:::::::::$fingerprint:" || {
	echo "keys/bashclub-archive-keyring.gpg hat nicht den Fingerprint $fingerprint" >&2
	exit 1
}
work=/build
mkdir -p "$work"
cd "$work"
# Kernel-Linien (bashclub-zfs-kernel): ABI aus dem Metapaket, z. B.
# 6.12.113+deb13-amd64 (Depends openzfs-zfs-modules-<abi>); live-build
# installiert linux-image-<abi> der Linie stable. Liegt auch
# bashclub-zfs-kernel-backports bei den Paketen, kommt der Kernel der Linie
# aktuell (<suite>-backports) samt ZFS-Modul dazu: zweiter Eintrag im
# Bootmenü, Firmware des Live-Systems aus Backports (abwärtskompatibel)
meta_abi() {
	dpkg-deb -f "$1" Depends | tr ',' '\n' | sed -n 's/^ *openzfs-zfs-modules-\([^ ]*\).*/\1/p' | head -n 1
}
set -- /debs/bashclub-zfs-kernel_*.deb
if [ ! -f "$1" ] || [ $# != 1 ]; then
	echo "genau ein bashclub-zfs-kernel_*.deb erwartet: $*" >&2
	exit 1
fi
abi=$(meta_abi "$1")
[ -n "$abi" ] || { echo "$1: keine Abhängigkeit openzfs-zfs-modules-<abi>" >&2; exit 1; }
bpo_abi=""
set -- /debs/bashclub-zfs-kernel-backports_*.deb
if [ -f "$1" ]; then
	bpo_abi=$(meta_abi "$1")
	[ -n "$bpo_abi" ] || { echo "$1: keine Abhängigkeit openzfs-zfs-modules-<abi>" >&2; exit 1; }
	ls /debs/openzfs-zfs-modules-"$bpo_abi"_*.deb >/dev/null 2>&1 ||
		{ echo "$1: ZFS-Modul openzfs-zfs-modules-$bpo_abi fehlt bei den Paketen" >&2; exit 1; }
	# Gleiches Userland wie stable (bashclub-zfs-kernel baut beide Linien
	# zusammen); bleibt die Linie aktuell stehen, passt sie nicht mehr dazu
	want=$(dpkg-deb -f "$1" Depends | tr ',' '\n' | sed -n 's/^ *openzfs-zfsutils (= \(.*\))$/\1/p')
	have=$(dpkg-deb -f /debs/openzfs-zfsutils_*.deb Version)
	if [ "$want" != "$have" ]; then
		echo "WARNUNG: $1 braucht openzfs-zfsutils $want, dabei ist $have; ISO ohne Kernel-Linie aktuell" >&2
		bpo_abi=""
	fi
	# Backports hält nur den neuesten Kernel vor: Ist der des Metapakets dort
	# nicht mehr zu haben (OpenZFS kennt den neuen noch nicht), ISO ohne die Linie
	echo "Types: deb
URIs: http://deb.debian.org/debian
Suites: $suite-backports
Components: main
Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg" >/etc/apt/sources.list.d/backports.sources
	apt-get update -qq
	if [ -n "$bpo_abi" ] && ! apt-cache show "linux-image-$bpo_abi" >/dev/null 2>&1; then
		echo "WARNUNG: linux-image-$bpo_abi nicht in $suite-backports, ISO ohne Kernel-Linie aktuell" >&2
		bpo_abi=""
	fi
fi
proxy=""
[ -n "${APT_PROXY:-}" ] && proxy="--apt-http-proxy $APT_PROXY"
backports=""
[ -n "$bpo_abi" ] && backports="--backports true"
# shellcheck disable=SC2086
lb config --distribution "$suite" --archive-areas "main contrib non-free-firmware" \
	--debian-installer none --linux-packages "linux-image-${abi%-amd64}" --linux-flavours amd64 --binary-images iso-hybrid \
	--bootloaders "syslinux,grub-efi" --uefi-secure-boot enable --memtest memtest86+ \
	--iso-volume "$PRODUCT_VOLUME" --iso-application "$PRODUCT_NAME" \
	--iso-publisher "$ISO_PUBLISHER" --apt-recommends false $proxy $backports \
	--mirror-binary https://deb.debian.org/debian/ --mirror-binary-security https://security.debian.org/debian-security/ \
	--bootappend-live "boot=live components noprompt locales=de_DE.UTF-8 keyboard-layouts=de timezone=Europe/Berlin" \
	>/dev/null
cp -r /src/iso/config/. config/
if [ -n "$bpo_abi" ]; then
	# Kernel der Linie aktuell mit ZFS-Modul (lokales Repo) neben stable;
	# Kernel und Firmware aus Backports wie mit bashclub-zfs-kernel-backports
	printf 'linux-image-%s\nopenzfs-zfs-modules-%s\n' "$bpo_abi" "$bpo_abi" >config/package-lists/bashclub-backports.list.chroot
	mkdir -p config/archives
	printf 'Package: linux-* firmware-*\nPin: release n=%s-backports\nPin-Priority: 500\n' "$suite" >config/archives/bashclub-backports.pref.chroot
fi
# Bootloader: Zeitlimit 5 s (sonst wartet das Menü ewig), eigener Menütext,
# kein Piepton
lb_share=/usr/share/live/build/bootloaders
mkdir -p config/bootloaders
cp -r "$lb_share/grub-pc" "$lb_share/isolinux" "$lb_share/syslinux_common" config/bootloaders/
rm -f config/bootloaders/grub-pc/splash.png config/bootloaders/isolinux/splash.png
# gfxpayload=keep weg: Der Kernel wählt die Auflösung selbst, statt GRUBs
# 800x600 zu übernehmen und danach umzuschalten
sed -i -e 's/^set default=0$/set default=0\nset timeout=5/' -e '/^insmod play$/d' -e '/^play /d' \
	-e '/gfxpayload=keep/d' config/bootloaders/grub-pc/config.cfg
sed -i 's/^timeout 0$/timeout 50/' config/bootloaders/isolinux/isolinux.cfg
# Branding: Splash mit Logo (ISO_SPLASH), Auswahl und Fortschritt in der
# Akzentfarbe (ACCENT_COLOR, bashclub: Orange)
sed "s|@PRODUCT_NAME@|$PRODUCT_NAME|g" "$splash" >config/bootloaders/splash.svg
sed -i -e 's/^title-text: .*/title-text: ""/' -e "s/selected_item_color= \"#ffffff\"/selected_item_color= \"#$accent\"/" \
	-e "s/fg_color = \"#ffffff\"/fg_color = \"#$accent\"/" config/bootloaders/grub-pc/live-theme/theme.txt
sed -i "s/#76a1d0ff/#ff$accent/g" config/bootloaders/syslinux_common/stdmenu.cfg
# Eigene Menüs: Deutsch (Standard), Englisch, Grafik-Kompatibilität, Memtest
sed "s|@PRODUCT_NAME@|$PRODUCT_NAME|g" /src/iso/bootloaders/grub.cfg >config/bootloaders/grub-pc/grub.cfg
sed "s|@PRODUCT_NAME@|$PRODUCT_NAME|g" /src/iso/bootloaders/live.cfg.in >config/bootloaders/syslinux_common/live.cfg.in
# Einträge der Linie aktuell (Blöcke BACKPORTS-BEGIN … -END) nur mit ihrem Kernel
for cfg in config/bootloaders/grub-pc/grub.cfg config/bootloaders/syslinux_common/live.cfg.in; do
	if [ -n "$bpo_abi" ]; then
		sed -i '/^# BACKPORTS-\(BEGIN\|END\)$/d' "$cfg"
	else
		sed -i '/^# BACKPORTS-BEGIN$/,/^# BACKPORTS-END$/d' "$cfg"
	fi
done
sed -i "s|@PRODUCT_NAME@|$PRODUCT_NAME|g" config/includes.chroot/etc/systemd/system/bashclub-installer.service
sed -i 's/Memory Diagnostic Tool (@MEMTEST_VERSION@)/Speichertest \/ Memory test (@MEMTEST_VERSION@)/; s/\^Memory Diagnostic Tool/^Speichertest \/ Memory test/' \
	config/bootloaders/grub-pc/memtest.cfg config/bootloaders/syslinux_common/memtest.cfg
sed -i '/memtest/Id' config/bootloaders/syslinux_common/utilities.cfg
# UEFI-Speichertest: eigener Eintrag in grub.cfg (signiert, mit Anleitung), Hook 9150
# isolinux kennt kein UTF-8, nur CP437 (Umlaute); Titel weg, das Logo steht darüber
iconv -f UTF-8 -t CP437 config/bootloaders/syslinux_common/live.cfg.in >/tmp/live.cfg.in
mv /tmp/live.cfg.in config/bootloaders/syslinux_common/live.cfg.in
sed -i 's/^menu title.*/menu title/' config/bootloaders/syslinux_common/menu.cfg
# Pakete für das Live-System (lokales Repo) und für die Zielinstallation; das
# Live-System braucht nur Kernel und OpenZFS, nicht ZBM und das Grundsystem.
# ZFSBootMenu: nur das Paket aus ZBM_PACKAGE (bashclub-zfsbootmenu oder das
# einer anderen Marke)
share=config/includes.chroot/usr/share/bashclub-install
mkdir -p config/packages.chroot "$share/packages"
for deb in /debs/*.deb; do
	case $(basename "$deb") in
	*-dbgsym_* | *-dev_* | *-test_* | *-doc_* | *-dkms_* | *-dracut_* | *pyzfs*) ;;
	"$ZBM_PACKAGE"_*) cp "$deb" "$share/packages/" ;;
	*-zfsbootmenu_*) echo "$(basename "$deb"): nicht ZBM_PACKAGE ($ZBM_PACKAGE), nicht auf der ISO" ;;
	bashclub-base_* | bashclub-branding-* | bashclub-archive-keyring_* | bashclub-boot-env_* | bashclub-updates_* | "$BASE_SLUG"_* | bashclub-debian_*)
		cp "$deb" "$share/packages/" ;;
	# Kernel-Linien: live-build installiert alles aus packages.chroot, die
	# Metapakete schließen sich aus; ins Live-System kommen beide Kernel mit
	# Modul (Paketlisten), das Metapaket der Linie aktuell nur für den Installer
	bashclub-zfs-kernel-backports_*)
		if [ -n "$bpo_abi" ]; then cp "$deb" "$share/packages/"; fi ;;
	openzfs-zfs-modules-*)
		case $(basename "$deb") in
		openzfs-zfs-modules-"$abi"_*) cp "$deb" config/packages.chroot/ && cp "$deb" "$share/packages/" ;;
		openzfs-zfs-modules-"${bpo_abi:-?}"_*) cp "$deb" config/packages.chroot/ && cp "$deb" "$share/packages/" ;;
		*) echo "$(basename "$deb"): keine Kernel-Linie dieser ISO, nicht auf der ISO" ;;
		esac ;;
	*) cp "$deb" config/packages.chroot/ && cp "$deb" "$share/packages/" ;;
	esac
done
# Signierter Speichertest für das Bootmenü der ISO (Hook 9150), aus dem ZBM-Paket
zbm_deb=""
for deb in /debs/"$ZBM_PACKAGE"_*.deb; do [ -f "$deb" ] && zbm_deb=$deb; done
[ -n "$zbm_deb" ] || { echo "Paket $ZBM_PACKAGE (ZBM_PACKAGE) fehlt in den Paketen" >&2; exit 1; }
dpkg-deb --fsys-tarfile "$zbm_deb" |
	tar -xO ./usr/lib/bashclub-zfsbootmenu/memtest86+x64.efi >"$share/memtest86+x64.efi"
# product.env auf der ISO: die des Repos und darüber die des abgeleiteten Produkts
cp /src/product.env "$share/product.env"
if [ -n "${PRODUCT_ENV_FILE:-}" ]; then
	printf '\n# --- %s (abgeleitetes Produkt, gilt über dem Obigen) ---\n' "$PRODUCT_ENV_FILE" >>"$share/product.env"
	cat "/overlay/$PRODUCT_ENV_FILE" >>"$share/product.env"
fi
# Zusatzpakete (EXTRA_DEBS) und Voreinstellungen (INSTALL_DEFAULTS) des
# abgeleiteten Produkts; der Installer liest sie dort
if [ -d /extra-debs ]; then
	mkdir -p "$share/extra-packages"
	cp /extra-debs/*.deb "$share/extra-packages/"
fi
if [ -d /defaults.d ]; then
	mkdir -p "$share/defaults.d"
	# *.yaml: Voreinstellungen, *.debconf: Vorbelegungen für debconf
	for f in /defaults.d/*.yaml /defaults.d/*.debconf; do
		if [ -f "$f" ]; then cp "$f" "$share/defaults.d/"; fi
	done
fi
# Menüpunkte des abgeleiteten Produkts für die Wiederherstellung (RECOVERY_D)
if [ -d /recovery.d ]; then
	mkdir -p "$share/recovery.d"
	for f in /recovery.d/*; do
		if [ -f "$f" ]; then install -m 0755 "$f" "$share/recovery.d/"; fi
	done
fi
cp -r /src/bashclub_install /src/schema /src/keys "$share/"
echo "$CHANNEL" > config/includes.chroot/usr/share/bashclub-install/channel
# Kernel je Linie für den Hook 9200-kernel-lines (feste Namen im Bootmenü)
{
	echo "stable $abi"
	if [ -n "$bpo_abi" ]; then echo "current $bpo_abi"; fi
} >config/includes.chroot/usr/share/bashclub-install/kernel-lines
# MOK-Zertifikat des Modulschlüssels: Der Assistent bietet an, es unter
# Secure Boot einzuschreiben
if [ -f /mok.der ]; then
	cp /mok.der config/includes.chroot/usr/share/bashclub-install/mok.der
fi
find config/includes.chroot/usr/share/bashclub-install -name __pycache__ -prune -exec rm -r {} +
# Übersetzungen des Installers (po/<sprache>.po → .mo)
for po in /src/po/*.po; do
	language=$(basename "$po" .po)
	mo=config/includes.chroot/usr/share/bashclub-install/bashclub_install/locale/$language/LC_MESSAGES
	mkdir -p "$mo"
	msgfmt --check -o "$mo/bashclub-install.mo" "$po"
done
iso="$PRODUCT_SLUG-$suite-$CHANNEL-$version-$(date -u +%Y%m%d-%H%M)-amd64.iso"
# Hinweis auf den Quellcode im Wurzelverzeichnis der ISO; die Quellen
# veröffentlicht die CI vor der ISO (bashclub-ci ci/sources.py)
manifest=$(echo "$SOURCES_URL" | sed -e "s|@CHANNEL@|$CHANNEL|g" -e "s|@ISO@|$iso|g")
mkdir -p config/includes.binary
sed -e "s|@PRODUCT_NAME@|$PRODUCT_NAME|g" -e "s|@MANIFEST@|$manifest|g" /src/iso/SOURCES.txt >config/includes.binary/SOURCES.txt
lb build >/build/lb.log 2>&1 || { tail -40 /build/lb.log; exit 1; }
mv live-image-amd64.hybrid.iso "/out/$iso"
cp /build/lb.log "/out/$iso.log"
# Alle Pakete, aus denen etwas auf der ISO landet: Live-System, was
# live-build für die Bootloader im chroot installiert hat, MokManager (shim-
# helpers) und die Pakete für die Zielinstallation (auch EXTRA_DEBS); Quellen dazu: ci/sources.py
{
	awk '{print $1, $2}' binary/live/filesystem.packages
	sed -n 's/^Unpacking \([^ :]*\)[^ ]* (\([^)]*\)).*/\1 \2/p' /build/lb.log
	for deb in /tmp/shim-helpers-amd64-signed_*.deb "$share"/packages/*.deb "$share"/extra-packages/*.deb; do
		[ -f "$deb" ] || continue
		# shellcheck disable=SC2016 # Platzhalter von dpkg-deb, nicht der Shell
		dpkg-deb -W --showformat '${Package} ${Version}\n' "$deb"
	done
} | sed 's/:[a-z0-9]* / /' | sort -u >"/out/$iso.packages"
[ "$(wc -l <"/out/$iso.packages")" -gt 100 ] || { echo "Paketliste der ISO unvollständig" >&2; exit 1; }
(cd /out && sha256sum "$iso" > "$iso.sha256")
ls -la "/out/$iso"
