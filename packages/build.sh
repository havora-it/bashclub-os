#!/bin/sh
# Pakete bashclub-base, bashclub-branding-default, bashclub-archive-keyring,
# bashclub-boot-env, bashclub-updates, das Metapaket <BASE_SLUG> (zieht alles, was von uns
# ins System kommt) und das Übergangspaket bashclub-debian bauen (Inhalt aus bashclub_install/system.py), in einem Container
# debian:<suite>.
#   packages/build.sh <suite> <ausgabe>
#   MOK_CERT: Zertifikat (DER) des Modulschlüssels, kommt nach bashclub-base
#   BUILD_NUMBER: Zähler (CI: Laufnummer), Version <bashclub-install>+b<n>
set -eu
suite=$1
mkdir -p "$2"
out=$(cd "$2" && pwd)
here=$(cd "$(dirname "$0")/.." && pwd)
: "${MOK_CERT:?MOK_CERT fehlt (Zertifikat des Modulschlüssels, DER)}"
mok=$(cd "$(dirname "$MOK_CERT")" && pwd)/$(basename "$MOK_CERT")
podman run --rm -v "$here:/src:ro,z" -v "$mok:/mok.der:ro,z" -v "$out:/out:z" -e BUILD_NUMBER="${BUILD_NUMBER:-0}" \
	-e http_proxy="${APT_PROXY:-}" "docker.io/library/debian:$suite" sh -euc '
	apt-get update -qq
	DEBIAN_FRONTEND=noninteractive apt-get install -qq -y --no-install-recommends python3 gettext librsvg2-bin netpbm >/dev/null
	cp -a /src /build && cd /build
	. ./product.env
	BASE_SLUG=${BASE_SLUG:-$PRODUCT_SLUG}
	sh po/build.sh
	version=$(sed -n "s/^__version__ = \"\(.*\)\"/\1/p" bashclub_install/__init__.py)+b$BUILD_NUMBER
	python3 -m bashclub_install.system /tmp/roots /mok.der
	# Plymouth: Logo und Balken als PNG
	theme=/tmp/roots/bashclub-branding-default/usr/share/plymouth/themes/bashclub
	rsvg-convert -w 480 iso/branding/bashclub-logo-horizontal-dark.svg -o "$theme/logo.png"
	ppmmake "#3b3e44" 320 6 | pnmtopng >"$theme/bar.png"
	ppmmake "#f07d1a" 320 6 | pnmtopng >"$theme/fill.png"
	# Desktop-Theme bashclub (Hintergrund „Prompt“) im Aufbau von desktop-base
	sh packages/branding/build-theme.sh /tmp/roots/bashclub-branding-default bashclub "$PRODUCT_NAME" bashclub iso/branding/theme-render.sh
	control() { # <paket> <architektur> <felder> <beschreibung>
		root=/tmp/roots/$1
		mkdir -p "$root/DEBIAN" "$root/usr/share/doc/$1"
		# Maschinenlesbar (DEP-5), mit Verweis auf die Quellen genau dieser Version
		cat >"$root/usr/share/doc/$1/copyright" <<C
Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/
Upstream-Name: bashclub-os
Upstream-Contact: Thorsten Spille <thorsten@bashclub.org>
Source: https://code.bashclub.org/bashclub/bashclub-os
Comment: Quellcode zu genau dieser Version:
 https://repo.bashclub.org/sources/manifests/deb/$1_$version.sources

Files: *
Copyright: 2026 Thorsten Spille <thorsten@bashclub.org> und bashclub-Mitwirkende
License: GPL-3.0-or-later

License: GPL-3.0-or-later
$(sed -e "s/^$/./" -e "s/^/ /" LICENSE)
C
		for s in preinst postinst postrm; do
			# „#BRANDING#“: Funktionen aus packages/branding/maintscript.sh (ohne #!)
			if [ -f "packages/$1/$s" ]; then
				sed 1d packages/branding/maintscript.sh >/tmp/branding.sh
				sed -e "/^#BRANDING#\$/{r /tmp/branding.sh" -e "d}" "packages/$1/$s" >"$root/DEBIAN/$s"
				chmod 0755 "$root/DEBIAN/$s"
			fi
		done
		if [ -f "packages/$1/conffiles" ]; then install -m 0644 "packages/$1/conffiles" "$root/DEBIAN/conffiles"; fi
		{
			echo "Package: $1"
			echo "Version: $version"
			echo "Architecture: $2"
			echo "Maintainer: bashclub <noreply@bashclub.org>"
			printf "%s" "$3"
			echo "Section: admin"
			echo "Priority: optional"
			echo "Installed-Size: $(du -sk "$root" | cut -f1)"
			printf "%s\n" "$4"
		} >"$root/DEBIAN/control"
		find "$root" -name __pycache__ -prune -exec rm -r {} +
		dpkg-deb --root-owner-group -b "$root" "/out/$1_${version}_$2.deb" >/dev/null
	}
	control bashclub-archive-keyring all "" "Description: Schlüssel der Paketquelle apt.bashclub.org
 Öffentlicher Schlüssel, mit dem apt.bashclub.org signiert ist; ein Wechsel
 des Schlüssels kommt so per apt."
	control bashclub-branding-default all "Provides: bashclub-branding
Conflicts: bashclub-branding
Replaces: bashclub-branding
Depends: plymouth, plymouth-label
" "Description: Branding von $PRODUCT_NAME
 Name der Marke für Begrüßung und Anmeldung, /etc/issue, Plymouth-Theme;
 Desktop-Theme bashclub (Hintergrund, Sperr- und Anmeldebildschirm) über die
 Alternativen von desktop-base, wirkt auch, wenn desktop-base später kommt.
 Andere Brandings (z. B. havora-branding) ersetzen dieses Paket."
	control bashclub-base all "Depends: bashclub-archive-keyring, bashclub-branding-default | bashclub-branding
Recommends: mokutil, openssh-server, kmod
" "Description: Grundsystem von $PRODUCT_NAME
 Begrüßung (motd) mit Hinweisen passend zu UEFI oder BIOS, Secure Boot, WLAN
 und SSH; Befehle bashclub-ssh-keyonly, bashclub-mok-enroll und
 bashclub-wifi-setup; Prompt und Farben der Shell; Zertifikat des
 bashclub-Schlüssels (MOK). Texte in allen Sprachen des Installers."
	r=/tmp/roots/bashclub-boot-env
	install -D -m 0755 packages/bashclub-boot-env/bashclub-be "$r/usr/sbin/bashclub-be"
	install -D -m 0644 packages/bashclub-boot-env/apt.conf "$r/etc/apt/apt.conf.d/80bashclub-boot-env"
	install -D -m 0644 packages/bashclub-boot-env/boot-env.conf "$r/etc/bashclub/boot-env.conf"
	install -D -m 0644 packages/bashclub-boot-env/bashclub-be-confirm.service "$r/usr/lib/systemd/system/bashclub-be-confirm.service"
	install -D -m 0644 packages/bashclub-boot-env/bashclub-be-prepare.service "$r/usr/lib/systemd/system/bashclub-be-prepare.service"
	install -D -m 0755 packages/bashclub-boot-env/checkmk-local "$r/usr/lib/check_mk_agent/local/bashclub-be"
	install -D -m 0644 packages/bashclub-boot-env/kernel.pref "$r/etc/apt/preferences.d/bashclub-kernel"
	install -D -m 0755 packages/bashclub-boot-env/probe-check-network "$r/usr/lib/bashclub-be/probe-check.d/10-network"
	install -D -m 0644 packages/bashclub-boot-env/unattended-upgrades.conf "$r/usr/lib/systemd/system/unattended-upgrades.service.d/bashclub-be.conf"
	install -D -m 0644 packages/bashclub-boot-env/journal-flush.conf "$r/usr/lib/systemd/system/systemd-journal-flush.service.d/bashclub-zfs.conf"
	install -D -m 0644 packages/bashclub-boot-env/journald.conf "$r/usr/lib/systemd/journald.conf.d/50-bashclub.conf"
	install -D -m 0644 packages/bashclub-boot-env/journal.tmpfiles "$r/usr/lib/tmpfiles.d/bashclub-journal.conf"
	control bashclub-boot-env all "Depends: openzfs-zfsutils | zfsutils-linux, util-linux, procps, kmod, initramfs-tools-core, linux-base, init-system-helpers, iproute2, iputils-ping
Recommends: bashclub-zfsbootmenu
" "Description: Boot Environments für $PRODUCT_NAME
 Snapshot des laufenden Boot Environments vor jedem dpkg-Lauf (APT-Hook,
 Aufbewahrung einstellbar), bashclub-be list/snapshot/prune, Reboot-Guard
 (startet jeder Kernel mit ZFS?), Sperre für Kernel ohne ZFS-Modul
 (apt-Pin und APT-Hook) und Neustart mit Probe-Boot und automatischem
 Rückfall auf den vorigen Stand, vorbereitet bei jedem Herunterfahren;
 bestätigt erst, wenn das Netz da ist (Prüfungen in probe-check.d);
 Rückfall-Meldung in motd, Anmeldebildschirm und als Checkmk-Local-Check;
 Werkseinstellung (bashclub-be factory-reset) aus dem Snapshot des Installers;
 dauerhaftes Journal auf <pool>/var/log außerhalb der Boot Environments."
	r=/tmp/roots/bashclub-updates
	install -D -m 0755 packages/bashclub-updates/bashclub-updates "$r/usr/sbin/bashclub-updates"
	install -D -m 0644 packages/bashclub-updates/updates.conf "$r/etc/bashclub/updates.conf"
	install -D -m 0644 packages/bashclub-updates/needrestart.conf "$r/etc/needrestart/conf.d/50-bashclub.conf"
	install -D -m 0644 packages/bashclub-updates/bashclub-reboot.service "$r/usr/lib/systemd/system/bashclub-reboot.service"
	install -D -m 0644 packages/bashclub-updates/bashclub-reboot.timer "$r/usr/lib/systemd/system/bashclub-reboot.timer"
	install -D -m 0644 packages/bashclub-updates/bashclub-updates-apply.service "$r/usr/lib/systemd/system/bashclub-updates-apply.service"
	install -D -m 0755 packages/bashclub-updates/checkmk-local "$r/usr/lib/check_mk_agent/local/bashclub-updates"
	# Erweiterungen (ADR 0021): Pakete legen ihre Skripte unter /usr/lib ab,
	# der Admin unter /etc/bashclub
	install -d "$r/usr/lib/bashclub-updates/busy.d" "$r/usr/lib/bashclub-updates/notify.d" \
		"$r/etc/bashclub/busy.d" "$r/etc/bashclub/notify.d"
	# python3-gi (bei unattended-upgrades nur empfohlen): Ohne GLib fragt
	# unattended-upgrade-shutdown nur ab und wartet beim Herunterfahren nicht
	# auf einen laufenden Lauf (Abfrageschleife endet beim ersten Durchgang),
	# dann bereitete bashclub-be-prepare den Probe-Boot parallel zu dpkg vor
	# bashclub-boot-env nur Suggests: Das Metapaket zieht es auf bashclub OS;
	# ohne (Debian auf ext4 als VM, z. B. Havora ADR 0043) startet
	# bashclub-updates mit systemctl reboot neu und zieht kein ZFS nach
	control bashclub-updates all "Depends: unattended-upgrades, python3-gi, needrestart, util-linux, procps, systemd, init-system-helpers
Suggests: bashclub-boot-env
" "Description: Automatische Updates für $PRODUCT_NAME
 unattended-upgrades für Debian und apt.bashclub.org, standardmäßig
 stündlich; Dienste startet needrestart neu. Neustart nur, wenn er nötig ist
 (neuer Kernel, /run/reboot-required): in einem Zeitfenster, sofort oder nie,
 auf bashclub OS immer über den Reboot-Guard und mit Probe-Boot
 (bashclub-boot-env), ohne Boot Environments mit systemctl reboot.
 Erweiterbar über busy.d (Aktivität hält den Neustart auf) und notify.d
 (Ankündigungen), Verschieben bis zu einer Frist.
 Einstellungen in /etc/bashclub/updates.conf, Checkmk-Local-Check."
	# Metapaket: neue Bausteine kommen als weitere Abhängigkeit per apt upgrade;
	# Kernel: Linie stable oder aktuell (schließen sich aus, bashclub-os#42)
	# qemu-guest-agent immer: Die Unit hängt am Kanal org.qemu.guest_agent.0
	# (BindsTo, Start per udev), läuft also nur in einer VM mit Gastagent
	# (KVM/Proxmox, netcup) und bleibt auf Hardware aus; als Abhängigkeit kommt
	# sie auch auf bestehende Systeme; packages/bashclub-os/postinst startet sie gleich
	control "$BASE_SLUG" all "Depends: bashclub-base, bashclub-boot-env, bashclub-updates, bashclub-zfsbootmenu, bashclub-zfs-kernel | bashclub-zfs-kernel-backports, apparmor, qemu-guest-agent
" "Description: $PRODUCT_NAME (Metapaket)
 Installiert alles, was von $PRODUCT_NAME ins System kommt: Kernel mit
 OpenZFS, ZFSBootMenu, Boot Environments, Grundsystem, Branding,
 Schlüssel der Paketquelle und den QEMU-Gastagenten (läuft nur in einer
 VM mit Gastagent-Kanal).
 Neue Bausteine kommen als weitere Abhängigkeit mit apt upgrade."
	# Übergang vom Arbeitsnamen (bis 2026-10-25): bashclub-debian zieht das
	# Metapaket nach, apt upgrade installiert es; entfällt nach dem ersten Release
	control bashclub-debian all "Depends: $BASE_SLUG
" "Description: Übergangspaket für $BASE_SLUG
 Früherer Name des Metapakets von $PRODUCT_NAME. Kann entfernt werden."
	ls -l /out
'
