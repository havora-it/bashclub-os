#!/bin/sh
# Läuft im Container (siehe build.sh)
set -eu
suite=$1
case ${CHANNEL:-} in
testing | release) ;;
*) echo "CHANNEL muss testing oder release sein" >&2; exit 1 ;;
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
# Kernel-ABI aus unserem Modulpaket, z. B. 6.12.113+deb13-amd64; live-build
# installiert linux-image-<abi> (davon hängt bashclub-zfs-kernel ab)
abi=$(basename /debs/openzfs-zfs-modules-*.deb | sed 's/^openzfs-zfs-modules-\(.*\)_[^_]*_[^_]*\.deb$/\1/')
proxy=""
[ -n "${APT_PROXY:-}" ] && proxy="--apt-http-proxy $APT_PROXY"
# shellcheck disable=SC2086
lb config --distribution "$suite" --archive-areas "main contrib non-free-firmware" \
	--debian-installer none --linux-packages "linux-image-${abi%-amd64}" --linux-flavours amd64 --binary-images iso-hybrid \
	--bootloaders "syslinux,grub-efi" --uefi-secure-boot enable --memtest memtest86+ \
	--iso-volume "BASHCLUB_DEBIAN" --iso-application "Debian bashclub Edition" \
	--iso-publisher "bashclub" --apt-recommends false $proxy \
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
cp /src/iso/branding/splash.svg config/bootloaders/splash.svg
sed -i -e 's/^title-text: .*/title-text: ""/' -e 's/selected_item_color= "#ffffff"/selected_item_color= "#f07d1a"/' \
	-e 's/fg_color = "#ffffff"/fg_color = "#f07d1a"/' config/bootloaders/grub-pc/live-theme/theme.txt
sed -i 's/#76a1d0ff/#fff07d1a/g' config/bootloaders/syslinux_common/stdmenu.cfg
# Eigene Menüs: Deutsch (Standard), Englisch, Grafik-Kompatibilität, Memtest
cp /src/iso/bootloaders/grub.cfg config/bootloaders/grub-pc/grub.cfg
cp /src/iso/bootloaders/live.cfg.in config/bootloaders/syslinux_common/live.cfg.in
sed -i 's/Memory Diagnostic Tool (@MEMTEST_VERSION@)/Speichertest \/ Memory test (@MEMTEST_VERSION@)/; s/\^Memory Diagnostic Tool/^Speichertest \/ Memory test/' \
	config/bootloaders/grub-pc/memtest.cfg config/bootloaders/syslinux_common/memtest.cfg
sed -i '/memtest/Id' config/bootloaders/syslinux_common/utilities.cfg
# UEFI-Speichertest: eigener Eintrag in grub.cfg (signiert, mit Anleitung), Hook 9150
# isolinux kennt kein UTF-8, nur CP437 (Umlaute); Titel weg, das Logo steht darüber
iconv -f UTF-8 -t CP437 config/bootloaders/syslinux_common/live.cfg.in >/tmp/live.cfg.in
mv /tmp/live.cfg.in config/bootloaders/syslinux_common/live.cfg.in
sed -i 's/^menu title.*/menu title/' config/bootloaders/syslinux_common/menu.cfg
# Pakete für das Live-System (lokales Repo) und für die Zielinstallation
mkdir -p config/packages.chroot config/includes.chroot/usr/share/bashclub-install/packages \
	config/includes.chroot/usr/share/bashclub-install/zbm
for deb in /debs/*.deb; do
	case $(basename "$deb") in
	*-dbgsym_* | *-dev_* | *-test_* | *-doc_* | *-dkms_* | *-dracut_* | *pyzfs*) ;;
	*) cp "$deb" config/packages.chroot/ && cp "$deb" config/includes.chroot/usr/share/bashclub-install/packages/ ;;
	esac
done
cp /zbm/zfsbootmenu.EFI /zbm/vmlinuz-bootmenu /zbm/initramfs-bootmenu.img config/includes.chroot/usr/share/bashclub-install/zbm/
# Speichertest für das installierte System (signiert, aus bashclub-zfsbootmenu), falls vorhanden
for f in memtest86+x64.efi memtest86+x64.bin; do
	if [ -f "/zbm/$f" ]; then cp "/zbm/$f" config/includes.chroot/usr/share/bashclub-install/zbm/; fi
done
# Plymouth-Theme für das installierte System: Logo und Balken als PNG
theme=config/includes.chroot/usr/share/bashclub-install/plymouth
mkdir -p "$theme"
cp /src/plymouth/bashclub.plymouth /src/plymouth/bashclub.script "$theme/"
rsvg-convert -w 480 /src/iso/branding/bashclub-logo-horizontal-dark.svg -o "$theme/logo.png"
ppmmake '#3b3e44' 320 6 | pnmtopng >"$theme/bar.png"
ppmmake '#f07d1a' 320 6 | pnmtopng >"$theme/fill.png"
cp -r /src/bashclub_install /src/schema /src/keys /src/shell config/includes.chroot/usr/share/bashclub-install/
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
lb build >/build/lb.log 2>&1 || { tail -40 /build/lb.log; exit 1; }
iso="bashclub-debian-$suite-$CHANNEL-$version-$(date -u +%Y%m%d-%H%M)-amd64.iso"
mv live-image-amd64.hybrid.iso "/out/$iso"
cp /build/lb.log "/out/$iso.log"
(cd /out && sha256sum "$iso" > "$iso.sha256")
ls -la "/out/$iso"
