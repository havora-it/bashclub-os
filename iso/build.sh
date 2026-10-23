#!/bin/sh
# ISO „Debian bashclub Edition“ bauen: Live-System mit unserem Kernel und
# OpenZFS, startet auf tty1 den Installer (TUI). live-build läuft in einem
# privilegierten Container debian:<suite> (chroot und Mounts).
#   iso/build.sh <suite> <debs> <zbm> <out>
#   <debs>: bashclub-zfs-kernel und openzfs-*.deb (aus bashclub-zfs-kernel)
#   <zbm>:  zfsbootmenu.EFI, vmlinuz-bootmenu, initramfs-bootmenu.img
#   APT_PROXY (z. B. http://10.91.0.20:3142): Paket-Cache
#   CHANNEL: testing (Standard) oder release – bashclub-Paketquelle der Installation
set -eu
suite=$1
debs=$(cd "$2" && pwd)
zbm=$(cd "$3" && pwd)
mkdir -p "$4"
out=$(cd "$4" && pwd)
here=$(cd "$(dirname "$0")/.." && pwd)
podman run --rm --privileged -v "$here:/src:ro" -v "$debs:/debs:ro" -v "$zbm:/zbm:ro" -v "$out:/out" \
	-e APT_PROXY="${APT_PROXY:-}" -e CHANNEL="${CHANNEL:-testing}" -e http_proxy="${APT_PROXY:-}" \
	"docker.io/library/debian:$suite" sh /src/iso/build-in-container.sh "$suite"
