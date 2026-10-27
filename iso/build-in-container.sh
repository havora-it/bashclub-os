#!/bin/sh
# Läuft im Container (siehe build.sh)
set -eu
suite=$1
case ${CHANNEL:-} in
testing | release) ;;
*) echo "CHANNEL muss testing oder release sein" >&2; exit 1 ;;
esac
# Name des Produkts (product.env, docs/umbenennung.md)
# shellcheck disable=SC1091
. /src/product.env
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
# Kernel-ABI aus unserem Modulpaket, z. B. 6.12.113+deb13-amd64; live-build
# installiert linux-image-<abi> (davon hängt bashclub-zfs-kernel ab)
abi=$(basename /debs/openzfs-zfs-modules-*.deb | sed 's/^openzfs-zfs-modules-\(.*\)_[^_]*_[^_]*\.deb$/\1/')
proxy=""
[ -n "${APT_PROXY:-}" ] && proxy="--apt-http-proxy $APT_PROXY"
# shellcheck disable=SC2086
lb config --distribution "$suite" --archive-areas "main contrib non-free-firmware" \
	--debian-installer none --linux-packages "linux-image-${abi%-amd64}" --linux-flavours amd64 --binary-images iso-hybrid \
	--bootloaders "syslinux,grub-efi" --uefi-secure-boot enable --memtest memtest86+ \
	--iso-volume "$PRODUCT_VOLUME" --iso-application "$PRODUCT_NAME" \
	--iso-publisher "bashclub" --apt-recommends false $proxy \
	--mirror-binary https://deb.debian.org/debian/ --mirror-binary-security https://security.debian.org/debian-security/ \
	--bootappend-live "boot=live components noprompt locales=de_DE.UTF-8 keyboard-layouts=de timezone=Europe/Berlin" \
	>/dev/null
cp -r /src/iso/config/. config/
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
# bashclub-Branding: Splash mit Logo, Auswahl und Fortschritt in Orange
sed "s|@PRODUCT_NAME@|$PRODUCT_NAME|g" /src/iso/branding/splash.svg >config/bootloaders/splash.svg
sed -i -e 's/^title-text: .*/title-text: ""/' -e 's/selected_item_color= "#ffffff"/selected_item_color= "#f07d1a"/' \
	-e 's/fg_color = "#ffffff"/fg_color = "#f07d1a"/' config/bootloaders/grub-pc/live-theme/theme.txt
sed -i 's/#76a1d0ff/#fff07d1a/g' config/bootloaders/syslinux_common/stdmenu.cfg
# Eigene Menüs: Deutsch (Standard), Englisch, Grafik-Kompatibilität, Memtest
sed "s|@PRODUCT_NAME@|$PRODUCT_NAME|g" /src/iso/bootloaders/grub.cfg >config/bootloaders/grub-pc/grub.cfg
sed "s|@PRODUCT_NAME@|$PRODUCT_NAME|g" /src/iso/bootloaders/live.cfg.in >config/bootloaders/syslinux_common/live.cfg.in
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
# Live-System braucht nur Kernel und OpenZFS, nicht ZBM und das Grundsystem
mkdir -p config/packages.chroot config/includes.chroot/usr/share/bashclub-install/packages
for deb in /debs/*.deb; do
	case $(basename "$deb") in
	*-dbgsym_* | *-dev_* | *-test_* | *-doc_* | *-dkms_* | *-dracut_* | *pyzfs*) ;;
	bashclub-zfsbootmenu_* | bashclub-base_* | bashclub-branding-* | bashclub-archive-keyring_* | bashclub-boot-env_* | bashclub-updates_* | "$PRODUCT_SLUG"_* | bashclub-debian_*)
		cp "$deb" config/includes.chroot/usr/share/bashclub-install/packages/ ;;
	*) cp "$deb" config/packages.chroot/ && cp "$deb" config/includes.chroot/usr/share/bashclub-install/packages/ ;;
	esac
done
# Signierter Speichertest für das Bootmenü der ISO (Hook 9150), aus bashclub-zfsbootmenu
dpkg-deb --fsys-tarfile /debs/bashclub-zfsbootmenu_*.deb |
	tar -xO ./usr/lib/bashclub-zfsbootmenu/memtest86+x64.efi >config/includes.chroot/usr/share/bashclub-install/memtest86+x64.efi
cp /src/product.env config/includes.chroot/usr/share/bashclub-install/
cp -r /src/bashclub_install /src/schema /src/keys config/includes.chroot/usr/share/bashclub-install/
echo "$CHANNEL" > config/includes.chroot/usr/share/bashclub-install/channel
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
manifest="https://repo.bashclub.org/sources/manifests/file/iso-$CHANNEL/$iso.sources"
mkdir -p config/includes.binary
sed -e "s|@PRODUCT_NAME@|$PRODUCT_NAME|g" -e "s|@MANIFEST@|$manifest|g" /src/iso/SOURCES.txt >config/includes.binary/SOURCES.txt
lb build >/build/lb.log 2>&1 || { tail -40 /build/lb.log; exit 1; }
mv live-image-amd64.hybrid.iso "/out/$iso"
cp /build/lb.log "/out/$iso.log"
# Alle Pakete, aus denen etwas auf der ISO landet: Live-System, was
# live-build für die Bootloader im chroot installiert hat, MokManager (shim-
# helpers) und die Pakete für die Zielinstallation; Quellen dazu: ci/sources.py
{
	awk '{print $1, $2}' binary/live/filesystem.packages
	sed -n 's/^Unpacking \([^ :]*\)[^ ]* (\([^)]*\)).*/\1 \2/p' /build/lb.log
	for deb in /tmp/shim-helpers-amd64-signed_*.deb config/includes.chroot/usr/share/bashclub-install/packages/*.deb; do
		# shellcheck disable=SC2016 # Platzhalter von dpkg-deb, nicht der Shell
		dpkg-deb -W --showformat '${Package} ${Version}\n' "$deb"
	done
} | sed 's/:[a-z0-9]* / /' | sort -u >"/out/$iso.packages"
[ "$(wc -l <"/out/$iso.packages")" -gt 100 ] || { echo "Paketliste der ISO unvollständig" >&2; exit 1; }
(cd /out && sha256sum "$iso" > "$iso.sha256")
ls -la "/out/$iso"
