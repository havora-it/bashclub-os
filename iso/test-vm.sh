#!/bin/sh
# ISO auf Proxmox der Sandbox prüfen (als root auf dem Proxmox-Host):
#  1. normaler Start (UEFI): Assistent erscheint auf tty1 → Bildschirmfoto
#  2. unbeaufsichtigt (UEFI und BIOS): Kernel und initrd aus der ISO direkt
#     gestartet mit bashclub.config=<URL>, Mirror installiert, danach Start
#     von den Platten und Prüfung per SSH
#   iso/test-vm.sh <iso> [--keep]
#  4. Netz im Live-System: DHCP lesen, feste Adresse, zurück zu DHCP
#   ONLY=start: nur Teil 1 (Bootmenü, Assistent); ONLY=secureboot: nur Teil 3;
#   ONLY=install: nur Teil 2; ONLY=network: nur Teil 4
set -u
iso=$1
keep=${2:-}
vmid=9250
installed=10.91.0.150
mac=52:54:00:91:00:50
web=10.91.0.1
port=8099
work=/root/iso-test
tests=$(cd "$(dirname "$0")/../test" && pwd)
failed=0
ssh_opts="-o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ConnectTimeout=5"
# shellcheck disable=SC2086,SC2029
on() { timeout 600 ssh $ssh_opts "root@$installed" "cd /; $*"; }
check() {
	name=$1
	shift
	if "$@" >/tmp/iso-test.out 2>&1; then
		echo "OK     $name"
	else
		echo "FEHLER $name"
		sed 's/^/       /' /tmp/iso-test.out | tail -10
		failed=$((failed + 1))
	fi
}
reachable() {
	for _ in $(seq 90); do on true 2>/dev/null && return 0; sleep 5; done
	return 1
}
stopped() {
	for _ in $(seq "$1"); do
		[ "$(qm status "$vmid" | cut -d' ' -f2)" = stopped ] && return 0
		sleep 5
	done
	return 1
}
fresh_vm() { # $1: ovmf|seabios
	if qm status "$vmid" >/dev/null 2>&1; then
		qm stop "$vmid" >/dev/null 2>&1
		qm destroy "$vmid" --purge >/dev/null || exit 1
	fi
	qm create "$vmid" --name bashclub-iso-test --memory 4096 --cores 2 --machine q35 \
		--bios "$1" --scsihw virtio-scsi-single --net0 virtio=$mac,bridge=vmbr1 --serial0 socket \
		--scsi1 local-lvm:10 --scsi2 local-lvm:10 --ide2 "local:iso/$(basename "$iso"),media=cdrom" \
		--boot "order=ide2;scsi1;scsi2" >/dev/null || exit 1
	if [ "$1" = ovmf ]; then
		# Secure Boot aus: das ZFS-Modul der Live-ISO braucht sonst den MOK-Schlüssel
		qm set "$vmid" --efidisk0 local-lvm:1,efitype=4m,pre-enrolled-keys=0 >/dev/null || exit 1
	fi
}
disk() { echo "/dev/disk/by-id/scsi-0QEMU_QEMU_HARDDISK_drive-scsi$1"; }

mkdir -p "$work/mnt" "$work/www"
cp "$tests/live-network.py" "$work/www/"
cp "$iso" /var/lib/vz/template/iso/
mount -o loop,ro "$iso" "$work/mnt" || exit 1
cp "$work/mnt/live/vmlinuz" "$work/mnt/live/initrd.img" "$work/"
umount "$work/mnt"
key=$(cat /root/.ssh/id_ed25519.pub)
hash=$(printf 'bashclub-test\n' | openssl passwd -6 -stdin)
cat >"$work/www/install.yaml" <<Y
version: 1
hostname: bashclub-iso
ssh_authorized_keys: ["$key"]
users: [{name: admin, password_hash: '$hash'}]
mirror: http://10.91.0.20:3142/deb.debian.org/debian
network: {dhcp: false, mac: '$mac', address: $installed/24, gateway: 10.91.0.1, dns: [9.9.9.9]}
pools:
  - {name: rpool, boot: true, layout: mirror, disks: [$(disk 1), $(disk 2)]}
Y
python3 -m http.server -b "$web" -d "$work/www" "$port" >/dev/null 2>&1 &
httpd=$!
# DHCP im NAT-Netz liefert der Dienst sandbox-dhcp des Proxmox (.220–.249)
trap 'kill $httpd 2>/dev/null' EXIT

starts="ovmf seabios"
[ -n "${ONLY:-}" ] && [ "${ONLY:-}" != start ] && starts=""
for fw in $starts; do
	echo "== 1. Start von der ISO ($fw): Bootmenü und Assistent"
	fresh_vm "$fw"
	qm start "$vmid"
	# Bootmenü mit bashclub-Logo (Zeitlimit 5 s) als Bild für die Sichtprüfung
	# GRUB unter OVMF erscheint nach etwa 10 s, isolinux unter SeaBIOS nach 2 s
	menu=11
	[ "$fw" = seabios ] && menu=3
	sleep "$menu"
	echo "screendump $work/menu-$fw.ppm" | qm monitor "$vmid" >/dev/null 2>&1
	sleep $((150 - menu))
	echo "screendump $work/wizard-$fw.ppm" | qm monitor "$vmid" >/dev/null 2>&1
	sleep 2
	# Assistent statt Bootmenü und nicht zerrissen: Fenster in Grafit #3b3e44
	# als zusammenhängende Fläche und Orange #f07d1a (Markenpalette der Konsole)
	check "Assistent auf tty1 in Markenfarben ($work/wizard-$fw.ppm)" python3 -c "
import sys; d = open('$work/wizard-$fw.ppm', 'rb').read()
sys.exit(0 if d.count(bytes([0x3b, 0x3e, 0x44]) * 50) > 200 and d.count(bytes([0xf0, 0x7d, 0x1a])) > 100 else 1)"
done

fws="ovmf seabios"
[ -n "${ONLY:-}" ] && [ "${ONLY:-}" != install ] && fws=""
for fw in $fws; do
	echo "== 2. Unbeaufsichtigt ($fw)"
	fresh_vm "$fw"
	cmdline="boot=live components noprompt locales=de_DE.UTF-8 keyboard-layouts=de console=ttyS0,115200 console=tty0 bashclub.config=http://$web:$port/install.yaml"
	qm set "$vmid" --args "-kernel $work/vmlinuz -initrd $work/initrd.img -append '$cmdline'" >/dev/null
	qm start "$vmid"
	check "Installation endet mit Ausschalten ($fw)" stopped 240
	qm set "$vmid" --delete args >/dev/null
	qm set "$vmid" --ide2 none,media=cdrom --boot "order=scsi1;scsi2" >/dev/null
	qm start "$vmid"
	# Startbilder für die Sichtprüfung: ZBM-Splash (UEFI), ZBM, Plymouth
	for t in 4 8 14 22 32; do
		sleep $((t - ${last:-0}))
		last=$t
		echo "screendump $work/boot-$fw-$t.ppm" | qm monitor "$vmid" >/dev/null 2>&1
	done
	last=0
	check "installiertes System erreichbar ($fw)" reachable
	check "Root auf ZFS, Mirror, unser Kernel ($fw)" on "test \$(findmnt -no SOURCE /) = rpool/ROOT/debian && zpool status rpool | grep -q mirror && modinfo -F signer zfs | grep -q bashclub"
	check "Land DE: Europe/Berlin, Tastatur de, Locale de_DE ($fw)" on "test \$(readlink /etc/localtime) = /usr/share/zoneinfo/Europe/Berlin && grep -q 'XKBLAYOUT=\"de\"' /etc/default/keyboard && grep -q LANG=de_DE.UTF-8 /etc/default/locale && locale -a | grep -qi de_DE.utf8"
	check "Benutzer admin mit sudo, Passwort gesetzt ($fw)" on "id -nG admin | grep -qw sudo && test \$(passwd -S admin | cut -d' ' -f2) = P"
	check "NetworkManager: Verbindung an der MAC, feste Adresse, keine Standardverbindungen ($fw)" on "systemctl is-active -q NetworkManager && grep -q 'mac-address=$mac' /etc/NetworkManager/system-connections/bashclub.nmconnection && grep -q 'no-auto-default=\\*' /etc/NetworkManager/conf.d/10-bashclub.conf && test \$(nmcli -g GENERAL.CONNECTION device show \$(ip -o -4 addr show | awk '/$installed/ {print \$2}')) = bashclub && ! dpkg -l ifupdown 2>/dev/null | grep -q ^ii"
	# Die Antwortdatei hat einen SSH-Schlüssel: Passwort-Anmeldung aus, also kein SSH-Hinweis
	check "Plymouth-Theme bashclub, quiet splash, motd und issue, kein SSH-Hinweis mit Schlüssel ($fw)" on "test \$(plymouth-set-default-theme) = bashclub && zfs get -H -o value org.zfsbootmenu:commandline rpool/ROOT | grep -q splash && grep -q 'Debian bashclub Edition' /etc/update-motd.d/20-bashclub && test ! -s /etc/motd && grep -q 'Debian bashclub Edition' /etc/issue.d/10-bashclub.issue && test -z \"\$(sh /etc/update-motd.d/50-bashclub-ssh)\""
	check "Shell: bash-completion, Farben für root und admin ($fw)" on "dpkg -l bash-completion | grep -q ^ii && test -f /etc/bashclub/bashrc && grep -q /etc/bashclub/bashrc /root/.bashrc /home/admin/.bashrc"
	# sanoid verlangt zfsutils-linux: Provides von openzfs-zfsutils muss reichen
	check "fremdes Paket mit Depends zfsutils-linux installierbar ($fw)" on "apt-get install -s -q sanoid 2>&1 | grep -q '^Inst sanoid' && ! apt-get install -s -q sanoid 2>&1 | grep -q '^Inst zfsutils-linux'"
	if [ "$fw" = ovmf ]; then hint=UEFI-Setup; other=Umschalt; else hint=Umschalt; other=UEFI-Setup; fi
	check "motd passend zur Firmware, bashclub-ssh-keyonly ($fw)" on "sh /etc/update-motd.d/20-bashclub | grep -q $hint && ! sh /etc/update-motd.d/20-bashclub | grep -q $other && bashclub-ssh-keyonly | grep -q bereits"
	check "Speichertest auf der ESP ($fw)" on "mount $(disk 1)-part1 /mnt && test -f /mnt/EFI/memtest/grubx64.efi && test -f /mnt/memtest/memtest86+x64.bin && grep -q 'LABEL memtest' /mnt/syslinux/syslinux.cfg; r=\$?; umount /mnt; exit \$r"
	if [ "$fw" = ovmf ]; then
		check "UEFI-Einträge: bashclub zuerst, memtest dahinter ($fw)" on "efibootmgr | grep -q 'bashclub memtest' && test \"\$(efibootmgr | sed -n 's/^BootOrder: //p' | cut -d, -f1)\" = \"\$(efibootmgr | sed -n 's/^Boot\\([0-9A-F]*\\)\\* bashclub 1.*/\\1/p')\""
	fi
	check "Paketquellen: non-free-firmware, bashclub testing ($fw)" on "grep -q 'Components: main non-free-firmware' /etc/apt/sources.list.d/debian.sources && grep -q 'apt.bashclub.org/testing/' /etc/apt/sources.list.d/bashclub.sources && apt-get update -q 2>&1 | grep -q apt.bashclub.org && ! apt-get update -q 2>&1 | grep -qE '^(E|W):'"
done

if [ -z "${ONLY:-}" ] || [ "${ONLY:-}" = secureboot ]; then
	echo "== 3. Secure Boot ohne bashclub-Schlüssel: Einschreiben aus dem Assistenten"
	fresh_vm ovmf
	qm set "$vmid" --delete efidisk0 >/dev/null
	qm set "$vmid" --efidisk0 local-lvm:1,efitype=4m,pre-enrolled-keys=1 >/dev/null
	qm start "$vmid"
	sleep 150
	echo "screendump $work/secureboot.ppm" | qm monitor "$vmid" >/dev/null 2>&1
	# Frage „Jetzt einschreiben?“ mit Ja (vorausgewählt) beantworten; MokManager
	# über die serielle Konsole bedienen (Passwort wie im Installer)
	python3 "$tests/mokenroll.py" "$vmid" bashclub /tmp/iso-mok-serial.log >/tmp/iso-mok.out 2>&1 &
	enroll=$!
	sleep 2
	qm sendkey "$vmid" ret
	check "MokManager bedient" wait "$enroll"
	sleep 120
	check "Schlüssel eingeschrieben, ZFS-Modul geladen" sh -c "python3 '$tests/serial-run.py' '$vmid' \
		'sudo mokutil --test-key /usr/share/bashclub-install/mok.der; sudo mokutil --sb-state; lsmod | grep -c ^zfs' 300 \
		| tee /dev/stderr | grep -q 'is already enrolled'"
fi

if [ -z "${ONLY:-}" ] || [ "${ONLY:-}" = network ]; then
	echo "== 4. Netz im Live-System"
	fresh_vm ovmf
	qm start "$vmid"
	sleep 150
	check "DHCP lesen, feste Adresse, zurück zu DHCP" sh -c "python3 '$tests/serial-run.py' '$vmid' \
		'curl -fsS http://$web:$port/live-network.py | sudo PYTHONPATH=/usr/share/bashclub-install python3 - 10.91.0.151/24 10.91.0.1 http://10.91.0.20:3142' 600 \
		| tee /dev/stderr | grep -q NETZ-OK"
fi

if [ "$keep" != --keep ]; then
	qm stop "$vmid" >/dev/null 2>&1
	qm destroy "$vmid" --purge >/dev/null
	echo "== VM $vmid gelöscht"
fi
echo "== Ergebnis: $failed Fehler"
[ "$failed" -eq 0 ]
