#!/bin/sh
# ISO bauen (Name aus product.env): Live-System mit unserem Kernel und
# OpenZFS, startet auf tty1 den Installer (TUI). live-build läuft in einem
# privilegierten Container debian:<suite> (chroot und Mounts).
#   iso/build.sh <suite> <debs> <out>
#   <debs>: unsere Pakete: bashclub-zfs-kernel und openzfs-*, bashclub-zfsbootmenu
#           (beide aus apt.bashclub.org), bashclub-base, -branding-default und
#           -archive-keyring und das Metapaket (packages/build.sh)
#   APT_PROXY (z. B. http://10.91.0.20:3142): Paket-Cache
#   CHANNEL: testing (Standard) oder release – bashclub-Paketquelle der Installation
#   MOK_CERT: Zertifikat (DER) des Schlüssels, mit dem die ZFS-Module signiert sind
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
# shellcheck disable=SC2086
podman run --rm --privileged $mok -v "$here:/src:ro" -v "$debs:/debs:ro" -v "$out:/out" \
	-e APT_PROXY="${APT_PROXY:-}" -e CHANNEL="${CHANNEL:-testing}" -e http_proxy="${APT_PROXY:-}" \
	"docker.io/library/debian:$suite" sh /src/iso/build-in-container.sh "$suite"
