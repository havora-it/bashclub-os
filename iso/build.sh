#!/bin/sh
# ISO bauen (Name aus product.env): Live-System mit unserem Kernel und
# OpenZFS, startet auf tty1 den Installer (TUI). live-build läuft in einem
# privilegierten Container debian:<suite> (chroot und Mounts).
#   iso/build.sh <suite> <debs> <out>
#   <debs>: unsere Pakete: bashclub-zfs-kernel und openzfs-*, bashclub-zfsbootmenu bzw. ZBM_PACKAGE
#           (beide aus apt.bashclub.org), bashclub-base, -branding-default und
#           -archive-keyring und das Metapaket (packages/build.sh)
#   APT_PROXY (z. B. http://10.91.0.20:3142): Paket-Cache
#   CHANNEL: testing (Standard) oder release – bashclub-Paketquelle der Installation
#   MOK_CERT: Zertifikat (DER) des Schlüssels, mit dem die ZFS-Module signiert sind
# Abgeleitetes Produkt (README „Ableiten“), alles optional:
#   PRODUCT_ENV: eigene product.env, gilt über der des Repos (Name, ISO-Name,
#                Branding, ZBM_PACKAGE …); Pfade darin relativ zu ihr
#   EXTRA_DEBS: Verzeichnis mit Paketen, die der Installer nach den eigenen
#               installiert (z. B. Branding, Anwendungen)
#   INSTALL_DEFAULTS: Verzeichnis mit *.yaml, Voreinstellungen des Installers
#                     (defaults.d, gelten, wo die Konfiguration nichts setzt),
#                     und *.debconf, Vorbelegungen für debconf vor den Zusatzpaketen
#   RECOVERY_D: Verzeichnis mit ausführbaren Dateien, die das Menü der
#               Wiederherstellung als eigene Punkte zeigt („# label: …“)
set -eu
suite=$1
debs=$(cd "$2" && pwd)
mkdir -p "$3"
out=$(cd "$3" && pwd)
here=$(cd "$(dirname "$0")/.." && pwd)
mok=""
if [ -n "${MOK_CERT:-}" ]; then
	mok="-v $(cd "$(dirname "$MOK_CERT")" && pwd)/$(basename "$MOK_CERT"):/mok.der:ro"
fi
# Abgeleitetes Produkt: product.env, Zusatzpakete, Voreinstellungen
extra="" overlay_file=""
if [ -n "${PRODUCT_ENV:-}" ]; then
	[ -f "$PRODUCT_ENV" ] || { echo "PRODUCT_ENV=$PRODUCT_ENV fehlt" >&2; exit 1; }
	extra="-v $(cd "$(dirname "$PRODUCT_ENV")" && pwd):/overlay:ro"
	overlay_file=$(basename "$PRODUCT_ENV")
fi
if [ -n "${EXTRA_DEBS:-}" ]; then
	ls "$EXTRA_DEBS"/*.deb >/dev/null || { echo "EXTRA_DEBS=$EXTRA_DEBS: keine Pakete" >&2; exit 1; }
	extra="$extra -v $(cd "$EXTRA_DEBS" && pwd):/extra-debs:ro"
fi
if [ -n "${INSTALL_DEFAULTS:-}" ]; then
	found=""
	for f in "$INSTALL_DEFAULTS"/*.yaml "$INSTALL_DEFAULTS"/*.debconf; do
		if [ -f "$f" ]; then found=1; fi
	done
	[ -n "$found" ] || { echo "INSTALL_DEFAULTS=$INSTALL_DEFAULTS: keine *.yaml oder *.debconf" >&2; exit 1; }
	extra="$extra -v $(cd "$INSTALL_DEFAULTS" && pwd):/defaults.d:ro"
fi
if [ -n "${RECOVERY_D:-}" ]; then
	[ -d "$RECOVERY_D" ] || { echo "RECOVERY_D=$RECOVERY_D fehlt" >&2; exit 1; }
	extra="$extra -v $(cd "$RECOVERY_D" && pwd):/recovery.d:ro"
fi
# shellcheck disable=SC2086
podman run --rm --privileged $mok $extra \
	-v "$here:/src:ro" -v "$debs:/debs:ro" -v "$out:/out" \
	-e APT_PROXY="${APT_PROXY:-}" -e CHANNEL="${CHANNEL:-testing}" -e http_proxy="${APT_PROXY:-}" \
	-e PRODUCT_ENV_FILE="$overlay_file" \
	"docker.io/library/debian:$suite" sh /src/iso/build-in-container.sh "$suite"
