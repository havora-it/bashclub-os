#!/bin/sh
# shellcheck disable=SC1111 # deutsche Anführungszeichen
# ISO auf dem Proxmox der Sandbox prüfen (als root auf dem Proxmox-Host).
# Die Teile laufen gleichzeitig, jeder in einer eigenen VM (eigene MAC/IP):
#  1. normaler Start (UEFI 9250, BIOS 9251): Bootmenü und Assistent als
#     Bildschirmfoto, Assistent in den Markenfarben
#  2. unbeaufsichtigt (UEFI 9252, BIOS 9253): Kernel und initrd aus der ISO
#     direkt gestartet mit bashclub.config=<URL>, Mirror installiert, danach
#     Start von den Platten und Prüfung per SSH; mit einem zweiten Pool
#     „rpool“ auf einer dritten Platte startet der eigene (GUID), sonst Menü;
#     hat die ISO die Kernel-Linie aktuell (/live/vmlinuz2), installiert BIOS
#     sie (bashclub.kernel=current), UEFI bleibt auf stable
#  3. Secure Boot ohne bashclub-Schlüssel (9254): Einschreiben aus dem Assistenten
#  4. Netz im Live-System (9255): DHCP, feste Adresse, WLAN gegen hostapd
#   iso/test-vm.sh <iso> [--keep]
#  5. MokManager aus dem Bootmenü der ISO (9256): Darstellung bei Secure Boot
#  6. Update (9257): mit der vorigen testing-ISO (Pulp) installieren, dann die
#     Pakete dieses Builds per apt (liegen sie als debs/ neben der ISO), wie bei
#     einem Nutzer: ohne Rückfragen, ZBM auf allen ESPs, Neustart, Rückfall
#  7. Probe-Boot (Watchdog i6300esb, zwei VMs parallel): 9258 Neustart nach
#     Update bestätigt das neue BE, Kernel-Panic fällt zurück; 9259 Hänger
#     fällt per Watchdog zurück, Quittieren, Probe aus dem Rückfall-BE
#  8. Secure Boot (9260): Schlüssel aus dem ISO-Menü, Installation über GRUB
#     mit Antwortdatei, Start über shim → ZBM, Probe-Boot (kexec unter Lockdown)
#  9. virtio-blk ohne Seriennummer wie bei netcup (nach Teil 1 in denselben VMs
#     9250/9251, UEFI ohne Secure Boot und BIOS): keine by-id-Namen, Antwortdatei
#     mit /dev/vda, Pool/ESP/Bootloader über by-path (bashclub-os#48); unter UEFI
#     vorher in Teil 1 „Ohne Schlüssel weiter“ bei der MOK-Frage
# Alle VMs haben den QEMU-Gastagenten (agent: 1); Teile 2 und 6 prüfen ihn
# mit qm agent ping (nach der Installation, nach dem Update ohne Neustart)
#   TEST_STORAGE=<Proxmox-Speicher>: Platten der Test-VMs (Standard e2e)
#   ONLY=start,install,secureboot,network,mokmanager,update,probe,sbprobe,virtio: nur diese Teile (Komma-Liste)
#   BPO_FW=seabios|ovmf|none: welcher unbeaufsichtigte Teil die Kernel-Linie
#     aktuell installiert (Standard seabios); SB_LINE=current: Teil 8 über den
#     Eintrag „neue Hardware“ (Kernel aus Backports unter Secure Boot)
# Statt fester Wartezeiten wird abgefragt (Bildschirmfoto, serielle Konsole).
set -u
iso=$1
keep=${2:-}
web=10.91.0.1
port=8099
work=/root/iso-test
# Platten der Test-VMs auf dem ZFS-Speicher „e2e“ (nur für Test-VMs);
# local-lvm teilen sich Runner und Infra-VMs und lief am 08.12.2026 mit
# den Test-VMs voll (Infra-VMs gingen in io-error)
storage=${TEST_STORAGE:-e2e}
tests=$(cd "$(dirname "$0")/../test" && pwd)
# Name des Produkts (product.env liegt neben iso/ und test/)
# shellcheck disable=SC1091
. "$(dirname "$0")/../product.env"
ssh_opts="-o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ConnectTimeout=5"
# Je Teil gesetzt (run): vmid, mac, installed
vmid='' mac='' installed=''
# Bus der beiden Platten in fresh_vm: scsi (Seriennummer, by-id) oder virtio (ohne)
bus=scsi
# Kernel-Linie aktuell auf der ISO (yes/leer), siehe unten
bpo=''

want() { [ -z "${ONLY:-}" ] || case ",$ONLY," in *",$1,"*) return 0 ;; *) return 1 ;; esac; }
# shellcheck disable=SC2086,SC2029
# Deutsch wie die Installation; LANG des SSH-Clients (SendEnv) gilt nicht
on() { timeout 600 ssh $ssh_opts "root@$installed" "cd /; unset LC_ALL LC_MESSAGES; export LANG=de_DE.UTF-8; $*"; }
check() {
	name=$1
	shift
	if "$@" >"$work/check-$vmid.out" 2>&1; then
		echo "OK     $name"
	else
		echo "FEHLER $name"
		sed 's/^/       /' "$work/check-$vmid.out" | tail -10
	fi
}
reachable() {
	for _ in $(seq 90); do on true 2>/dev/null && return 0; sleep 5; done
	return 1
}
# Neu gestartet: erreichbar und andere boot_id als $1
rebooted() {
	reachable && [ "$(on cat /proc/sys/kernel/random/boot_id)" != "$1" ]
}
# Vor Prüfungen, die bashclub-be confirm voraussetzen (bootfs, probe-failed,
# boot-times, Zustand der Unit): warten, bis confirm fertig ist (active =
# bestätigt bzw. nichts zu tun, failed = Rückfall), höchstens 400 s. SSH ist
# vor multi-user.target erreichbar, confirm läuft erst danach und wartet bis
# zu PROBE_CHECK_WAIT (höchstens 300 s) auf seine Prüfungen. Ohne
# Anführungszeichen, passt so in jede Befehlszeile für die VM: "$confirmed …"
# shellcheck disable=SC2016 # wird erst auf der VM ausgewertet
confirmed='for _ in $(seq 130); do systemctl show -P ActiveState bashclub-be-confirm.service | grep -qx -e active -e failed && break; sleep 3; done; systemctl show -P ActiveState bashclub-be-confirm.service | grep -qx -e active -e failed &&'
booted_from() { reachable && on efibootmgr | grep -q "BootCurrent: $1"; }
# QEMU-Gastagent (agent: 1 in fresh_vm): Unit aktiv und Antwort auf qm agent ping
guest_agent() {
	on "systemctl is-active qemu-guest-agent.service" || return 1
	for _ in $(seq 12); do qm agent "$vmid" ping && return 0; sleep 5; done
	return 1
}
stopped() {
	for _ in $(seq "$1"); do
		[ "$(qm status "$vmid" | cut -d' ' -f2)" = stopped ] && return 0
		sleep 5
	done
	return 1
}
screen() { echo "screendump $1" | qm monitor "$vmid" >/dev/null 2>&1; }
# Assistent (oder seine erste Frage) sichtbar und nicht zerrissen: Fenster in
# Grafit #3b3e44 als zusammenhängende Fläche und Orange #f07d1a (Markenpalette)
branded() {
	python3 -c "
import sys; d = open('$1', 'rb').read()
sys.exit(0 if d.count(bytes([0x3b, 0x3e, 0x44]) * 50) > 200 and d.count(bytes([0xf0, 0x7d, 0x1a])) > 100 else 1)"
}
wizard() { # $1: Bilddatei; fragt bis zu 5 min alle 5 s ab
	for _ in $(seq 60); do
		sleep 5
		screen "$1"
		sleep 1
		branded "$1" 2>/dev/null && return 0
	done
	return 1
}
memtest() { # $1: Bilddatei; memtest86+ bzw. MokManager: Bild überwiegend blau
	for _ in $(seq 24); do
		sleep 5
		screen "$1"
		sleep 1
		python3 -c "
import sys; d = open('$1', 'rb').read(); px = d[d.index(b'255\\n') + 4:]
blue = sum(1 for i in range(0, len(px) - 2, 3) if px[i + 2] > 140 and px[i] < 60 and px[i + 1] < 60)
sys.exit(0 if blue > len(px) // 3 // 4 else 1)" 2>/dev/null && return 0
	done
	return 1
}
fresh_vm() { # $1: ovmf|seabios, $2: ISO (Standard: die zu prüfende)
	image=${2:-$iso}
	if qm status "$vmid" >/dev/null 2>&1; then
		qm stop "$vmid" >/dev/null 2>&1
		qm destroy "$vmid" --purge >/dev/null || exit 1
	fi
	qm create "$vmid" --name "bashclub-iso-test-$vmid" --memory 4096 --cores 2 --machine q35 \
		--bios "$1" --scsihw virtio-scsi-single --net0 "virtio=$mac,bridge=vmbr1" --serial0 socket --agent 1 \
		--"${bus}1" "$storage:10" --"${bus}2" "$storage:10" --ide2 "local:iso/$(basename "$image"),media=cdrom" \
		--boot "order=ide2;${bus}1;${bus}2" >/dev/null || exit 1
	if [ "$1" = ovmf ]; then
		# Secure Boot aus: das ZFS-Modul der Live-ISO braucht sonst den MOK-Schlüssel
		qm set "$vmid" --efidisk0 "$storage:1,efitype=4m,pre-enrolled-keys=0" >/dev/null || exit 1
	fi
}
disk() { echo "/dev/disk/by-id/scsi-0QEMU_QEMU_HARDDISK_drive-scsi$1"; }
# Ruhiger Start: Hinweis von ZFSBootMenu auf dem Bildschirm: Fläche in
# Palette 0 (#2a2c30) mit roten Zeilen (Palette 1, #e8553e; das Orange des
# Firmware-Logos zählt nicht); fragt bis zu $2 s alle 2 s ab, Bild in $1
red_notice() {
	for _ in $(seq $(($2 / 2))); do
		screen "$1"
		python3 -c "
import sys; d = open('$1', 'rb').read(); px = d[d.index(b'255\\n') + 4:]
n = len(px) // 3; bg = sum(1 for i in range(0, len(px) - 2, 3) if (px[i], px[i + 1], px[i + 2]) == (0x2a, 0x2c, 0x30))
red = sum(1 for i in range(0, len(px) - 2, 3) if px[i] > 200 and 60 < px[i + 1] < 110 and 40 < px[i + 2] < 90)
sys.exit(0 if bg > n // 2 and red > 100 else 1)" 2>/dev/null && return 0
		sleep 2
	done
	return 1
}
# ZFSBootMenu-Menü nach Esc: warten, bis das Startbild steht (Logo-Grafit
# #3b3e44 auf Schwarz; Esc vorher öffnete das UEFI-Setup), dann 8 s lang
# Esc; das Menü (Fläche in Palette 0) muss erscheinen, danach Enter
esc_menu() {
	for _ in $(seq 120); do
		screen "$1"
		python3 -c "
import sys; d = open('$1', 'rb').read(); px = d[d.index(b'255\\n') + 4:]
n = len(px) // 3; logo = sum(1 for i in range(0, len(px) - 2, 3) if (px[i], px[i + 1], px[i + 2]) == (0x3b, 0x3e, 0x44))
black = sum(1 for i in range(0, len(px) - 2, 3) if px[i] + px[i + 1] + px[i + 2] == 0)
sys.exit(0 if logo > 5000 and black > n // 2 else 1)" 2>/dev/null && break
		sleep 0.5
	done
	for _ in $(seq 16); do
		qm sendkey "$vmid" esc >/dev/null 2>&1
		sleep 0.5
	done
	sleep 5
	screen "$1"
	sleep 1
	python3 -c "
import sys; d = open('$1', 'rb').read(); px = d[d.index(b'255\\n') + 4:]
n = len(px) // 3; bg = sum(1 for i in range(0, len(px) - 2, 3) if (px[i], px[i + 1], px[i + 2]) == (0x2a, 0x2c, 0x30))
sys.exit(0 if bg > n // 2 else 1)" || return 1
	! on true 2>/dev/null || return 1
	qm sendkey "$vmid" ret >/dev/null 2>&1
	reachable
}

part_start() { # $1: ovmf|seabios
	fw=$1
	echo "== 1. Start von der ISO ($fw): Bootmenü und Assistent"
	fresh_vm "$fw"
	qm start "$vmid"
	# Bootmenü mit bashclub-Logo (Zeitlimit 5 s) als Bild für die Sichtprüfung;
	# GRUB unter OVMF erscheint nach etwa 10 s, isolinux unter SeaBIOS nach 2 s
	if [ "$fw" = seabios ]; then sleep 3; else sleep 11; fi
	screen "$work/menu-$fw.ppm"
	check "Assistent auf tty1 in Markenfarben ($work/wizard-$fw.ppm)" wizard "$work/wizard-$fw.ppm"
	# UEFI ohne Secure Boot: Die MOK-Frage bietet den Schlüssel nur an,
	# „Ohne Schlüssel weiter“ führt in den Assistenten (bashclub-os#48)
	if [ "$fw" = ovmf ] && want virtio; then
		check "Secure Boot aus: „Ohne Schlüssel weiter“ → Assistent" mok_skip
	fi
}
# whiptail-Aufruf im Live-System über die serielle Konsole: enthält er $1?
dialog_has() {
	python3 "$tests/serial-run.py" "$vmid" "pgrep -a whiptail | tr '\\n' ' '" 300 | grep -q "$1"
}
mok_skip() {
	dialog_has 'Ohne Schlüssel weiter' || { echo "MOK-Frage nicht sichtbar"; return 1; }
	qm sendkey "$vmid" tab && sleep 1 && qm sendkey "$vmid" ret && sleep 3
	dialog_has 'bashclub-mok-enroll' || { echo "kein Hinweis auf bashclub-mok-enroll"; return 1; }
	qm sendkey "$vmid" ret && sleep 3
	dialog_has 'Sprache / Language'
}

part_virtio() { # $1: ovmf|seabios
	fw=$1
	echo "== 9. virtio-blk ohne Seriennummer ($fw)"
	bus=virtio
	fresh_vm "$fw"
	bus=scsi
	cmdline="boot=live components noprompt locales=de_DE.UTF-8 keyboard-layouts=de console=ttyS0,115200 console=tty0 bashclub.config=http://$web:$port/install-virtio-$fw.yaml"
	qm set "$vmid" --args "-kernel $work/vmlinuz -initrd $work/initrd.img -append '$cmdline'" >/dev/null
	qm start "$vmid"
	check "Installation auf /dev/vda + /dev/vdb endet mit Ausschalten ($fw)" stopped 240
	qm set "$vmid" --delete args >/dev/null
	qm set "$vmid" --ide2 none,media=cdrom --boot "order=virtio1;virtio2" >/dev/null
	qm start "$vmid"
	check "installiertes System erreichbar (virtio, $fw)" reachable
	check "keine by-id-Namen, Mirror über by-path, ONLINE (virtio, $fw)" on "! ls /dev/disk/by-id | grep -q '^virtio-' && test \$(zpool list -H -o health rpool) = ONLINE && zpool status rpool | grep -q mirror && test \$(zpool status -P rpool | grep -c '/dev/disk/by-path/.*-part2') = 2 && test \$(findmnt -no SOURCE /) = rpool/ROOT/debian"
	check "ZBM auf beiden ESPs aktuell (virtio, $fw)" on "test \$(bashclub-zbm-update --list | grep -c ': aktuell') = 2"
	if [ "$fw" = ovmf ]; then
		check "Booteinträge je Platte (virtio)" on "test \$(efibootmgr | grep -c 'bashclub [12]') = 2"
	else
		check "Start über BIOS/syslinux (virtio)" on "test ! -d /sys/firmware/efi && dd if=/dev/vda bs=440 count=1 2>/dev/null | cmp -s - /usr/lib/syslinux/mbr/gptmbr.bin"
	fi
	check "Boot-Pool-Platten für Probe-Zustand und ZBM-Update auffindbar (virtio, $fw)" on "test \$(zpool list -vHPL rpool | grep -c '/dev/vd[ab]2') = 2"
}

part_mokmanager() {
	echo "== 5. bashclub-Schlüssel aus dem Bootmenü der ISO (Secure Boot an)"
	fresh_vm ovmf
	qm set "$vmid" --delete efidisk0 >/dev/null
	qm set "$vmid" --efidisk0 "$storage:1,efitype=4m,pre-enrolled-keys=1" >/dev/null
	qm start "$vmid"
	# Im GRUB-Menü (Zeitlimit 5 s) den Eintrag per Taste k wählen
	for _ in $(seq 15); do
		sleep 1
		qm sendkey "$vmid" k >/dev/null 2>&1
	done
	# Live-System merkt vor und meldet es; OK startet neu, shim zeigt MokManager
	check "Meldung vorgemerkt sichtbar ($work/mok-menu.ppm)" wizard "$work/mok-menu.ppm"
	python3 "$tests/mokenroll.py" "$vmid" bashclub "$work/mok-menu-serial.log" >"$work/mok-menu.out" 2>&1 &
	enroll=$!
	sleep 2
	qm sendkey "$vmid" ret
	check "MokManager bedient (von shim gestartet)" wait "$enroll"
	check "Schlüssel eingeschrieben" sh -c "python3 '$tests/serial-run.py' '$vmid' \
		'sudo mokutil --test-key /usr/share/bashclub-install/mok.der' 400 | tee /dev/stderr | grep -q 'is already enrolled'"
}

part_install() { # $1: ovmf|seabios
	fw=$1
	echo "== 2. Unbeaufsichtigt ($fw)"
	fresh_vm "$fw"
	cmdline="boot=live components noprompt locales=de_DE.UTF-8 keyboard-layouts=de console=ttyS0,115200 console=tty0 bashclub.config=http://$web:$port/install-$fw.yaml"
	# Kernel-Linie: wie der Eintrag „neue Hardware“ (Kernel aus Backports,
	# bashclub.kernel=current, Antwortdatei ohne kernel_line)
	line=stable kernel=vmlinuz initrd=initrd.img
	if [ "$fw" = "${BPO_FW:-seabios}" ] && [ -n "$bpo" ]; then
		line=current kernel=vmlinuz2 initrd=initrd2.img cmdline="$cmdline bashclub.kernel=current"
	fi
	qm set "$vmid" --args "-kernel $work/$kernel -initrd $work/$initrd -append '$cmdline'" >/dev/null
	qm start "$vmid"
	check "Installation endet mit Ausschalten ($fw, Linie $line)" stopped 240
	qm set "$vmid" --delete args >/dev/null
	qm set "$vmid" --ide2 none,media=cdrom --boot "order=scsi1;scsi2" >/dev/null
	qm start "$vmid"
	# Startbilder für die Sichtprüfung: ZBM-Splash (UEFI), ZBM, Plymouth
	last=0
	for t in 4 8 14 22 32; do
		sleep $((t - last))
		last=$t
		screen "$work/boot-$fw-$t.ppm"
	done
	check "installiertes System erreichbar ($fw)" reachable
	check "Root auf ZFS, Mirror, unser Kernel ($fw)" on "test \$(findmnt -no SOURCE /) = rpool/ROOT/debian && zpool status rpool | grep -q mirror && modinfo -F signer zfs | grep -q bashclub"
	check "/home, /root, /var/log, /var/lib/containers außerhalb der BEs ($fw)" on "test \$(findmnt -no SOURCE /home) = rpool/home && test \$(findmnt -no SOURCE /root) = rpool/home/root && test \$(stat -c %a /root) = 700 && test \$(findmnt -no SOURCE /var/log) = rpool/var/log && test \$(findmnt -no SOURCE /var/lib/containers) = rpool/var/lib/containers && test -d /var/log/apt"
	check "Werkseinstellung: @werkseinstellung mit Hold, factory-reset --check ($fw)" on "test \$(zfs get -H -o value org.bashclub:be rpool/ROOT/debian@werkseinstellung) = factory && zfs holds -H rpool/ROOT/debian@werkseinstellung | grep -q bashclub-werkseinstellung && ! zfs destroy rpool/ROOT/debian@werkseinstellung 2>/dev/null && bashclub-be factory-reset --check | grep -q '^Werkseinstellung: rpool/ROOT/debian@werkseinstellung' && ! bashclub-be factory-reset --check | grep -q Features"
	check "Land DE: Europe/Berlin, Tastatur de, Locale de_DE ($fw)" on "test \$(readlink /etc/localtime) = /usr/share/zoneinfo/Europe/Berlin && grep -q 'XKBLAYOUT=\"de\"' /etc/default/keyboard && grep -q LANG=de_DE.UTF-8 /etc/default/locale && locale -a | grep -qi de_DE.utf8"
	check "Benutzer admin mit sudo, Passwort gesetzt ($fw)" on "id -nG admin | grep -qw sudo && test \$(passwd -S admin | cut -d' ' -f2) = P"
	check "NetworkManager: Verbindung an der MAC, feste Adresse, keine Standardverbindungen ($fw)" on "systemctl is-active -q NetworkManager && grep -q 'mac-address=$mac' /etc/NetworkManager/system-connections/bashclub.nmconnection && grep -q 'no-auto-default=\\*' /etc/NetworkManager/conf.d/10-bashclub.conf && test \$(nmcli -g GENERAL.CONNECTION device show \$(ip -o -4 addr show | awk '/$installed/ {print \$2}')) = bashclub && ! dpkg -l ifupdown 2>/dev/null | grep -q ^ii && ! dpkg -l wpasupplicant 2>/dev/null | grep -q ^ii"
	# Die Antwortdatei hat einen SSH-Schlüssel: Passwort-Anmeldung aus, also kein SSH-Hinweis
	check "Ruhiger Start: Kernel-Zeile, Marke, Plymouth im initramfs, Cursor für Anmeldung und Notfall ($fw)" on "test \"\$(zfs get -H -o value org.zfsbootmenu:commandline rpool/ROOT)\" = 'quiet splash loglevel=3 vt.global_cursor_default=0' && test \$(zfs get -H -o value org.bashclub:quiet-boot rpool/ROOT) = 1 && grep -q 'vt.global_cursor_default=0' /proc/cmdline && lsinitramfs /boot/initrd.img-\$(uname -r) | grep -q 'plymouth/themes/bashclub/bashclub.script' && systemctl cat getty@tty1.service emergency.service rescue.service | grep -c 'setterm --term linux --cursor on' | grep -qx 3 && /usr/lib/bashclub/quiet-boot && test -z \"\$(/usr/lib/bashclub/quiet-boot)\""
	check "Plymouth-Theme bashclub, quiet splash, motd und issue, kein SSH-Hinweis mit Schlüssel ($fw)" on "test \$(plymouth-set-default-theme) = bashclub && zfs get -H -o value org.zfsbootmenu:commandline rpool/ROOT | grep -q splash && sh /etc/update-motd.d/20-bashclub | grep -q '$PRODUCT_NAME' && test ! -s /etc/motd && grep -q '$PRODUCT_NAME' /etc/issue && ! grep -q 'Debian GNU' /etc/issue && dpkg-divert --list /etc/issue | grep -q issue.debian && test -z \"\$(sh /etc/update-motd.d/50-bashclub-ssh)\""
	check "Shell: bash-completion, Farben für root und admin ($fw)" on "dpkg -l bash-completion | grep -q ^ii && test -f /etc/bashclub/bashrc && grep -q /etc/bashclub/bashrc /root/.bashrc /home/admin/.bashrc"
	# sanoid verlangt zfsutils-linux: Provides von openzfs-zfsutils muss reichen
	check "fremdes Paket mit Depends zfsutils-linux installierbar ($fw)" on "apt-get install -s -q sanoid 2>&1 | grep -q '^Inst sanoid' && ! apt-get install -s -q sanoid 2>&1 | grep -q '^Inst zfsutils-linux'"
	if [ "$fw" = ovmf ]; then hint=UEFI-Setup other=Umschalt; else hint=Umschalt other=UEFI-Setup; fi
	# Unbeaufsichtigt wird der Schlüssel nur vorgemerkt (niemand bestätigt den MokManager):
	# unter UEFI Hinweis und Befehl, unter BIOS kein Hinweis
	if [ "$fw" = ovmf ]; then mok="grep -q bashclub-mok-enroll"; else mok="test -z \"\$(cat)\""; fi
	check "MOK-Hinweis in der motd passend zur Firmware ($fw)" on "test -f /usr/share/bashclub/mok.der && test -x /usr/sbin/bashclub-mok-enroll && sh /etc/update-motd.d/40-bashclub-mok | $mok && test -x /usr/sbin/bashclub-wifi-setup && test -z \"\$(sh /etc/update-motd.d/45-bashclub-wifi)\""
	check "motd passend zur Firmware, bashclub-ssh-keyonly ($fw)" on "sh /etc/update-motd.d/20-bashclub | grep -q $hint && ! sh /etc/update-motd.d/20-bashclub | grep -q $other && bashclub-ssh-keyonly | grep -q bereits"
	# Alles von uns kommt als Paket (ADR 0010) und gehört dpkg
	check "Metapaket $BASE_SLUG, Pakete bashclub-base, -branding-default, -archive-keyring, -boot-env, $ZBM_PACKAGE ($fw)" on "for p in $BASE_SLUG bashclub-base bashclub-branding-default bashclub-archive-keyring bashclub-boot-env bashclub-updates $ZBM_PACKAGE; do dpkg -s \$p | grep -q 'Status: install ok installed' || exit 1; done && dpkg -S /etc/update-motd.d/20-bashclub /usr/sbin/bashclub-ssh-keyonly /usr/share/keyrings/bashclub-archive-keyring.gpg /usr/share/plymouth/themes/bashclub/logo.png >/dev/null && test \$(dpkg-divert --listpackage /etc/issue) = bashclub-branding-default && ! ls /usr/local/sbin/bashclub-* 2>/dev/null"
	check "QEMU-Gastagent über das Metapaket, läuft, antwortet dem Host ($fw)" guest_agent
	check "motd in der Sprache des Systems ohne LANG, Englisch mit LANG=en ($fw)" on "env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin sh /etc/update-motd.d/20-bashclub | grep -q Speichertest && LANG=en_US.UTF-8 sh /etc/update-motd.d/20-bashclub | grep -q 'Memory test'"
	check "ZBM auf beiden ESPs aktuell, ohne Rückfall nach Neuinstallation ($fw)" on "test \$(bashclub-zbm-update --list | grep -c ': aktuell') = 2 && ! bashclub-zbm-update --list | grep -q 'vorige Version'"
	check "Speichertest auf der ESP ($fw)" on "mount $(disk 1)-part1 /mnt && test -f /mnt/EFI/memtest/grubx64.efi && test -f /mnt/memtest/memtest86+x64.bin && grep -q 'LABEL memtest' /mnt/syslinux/syslinux.cfg; r=\$?; umount /mnt; exit \$r"
	if [ "$fw" = ovmf ]; then
		check "UEFI-Einträge: bashclub zuerst, memtest dahinter ($fw)" on "efibootmgr | grep -q 'bashclub memtest' && test \"\$(efibootmgr | sed -n 's/^BootOrder: //p' | cut -d, -f1)\" = \"\$(efibootmgr | sed -n 's/^Boot\\([0-9A-F]*\\)\\* bashclub 1.*/\\1/p')\""
	fi
	if [ "$line" = current ]; then
		check "Linie aktuell: bashclub-zfs-kernel-backports, dessen Kernel läuft, ZFS-Modul signiert ($fw)" on "dpkg -s bashclub-zfs-kernel-backports | grep -q 'Status: install ok installed' && ! dpkg -s bashclub-zfs-kernel >/dev/null 2>&1 && dpkg-query -W -f '\${Depends}' bashclub-zfs-kernel-backports | grep -q \"linux-image-\$(uname -r) \" && dpkg -s linux-image-\$(uname -r) | grep -q '^Version: .*~bpo' && modinfo -F signer zfs | grep -q bashclub && test \$(linux-version list | wc -l) = 1"
		check "Linie aktuell: Pin aus dem Paket, Quelle backports, Firmware aus backports, Rest stable ($fw)" on "dpkg -S /etc/apt/preferences.d/bashclub-zfs-kernel-backports >/dev/null && test ! -e /etc/apt/preferences.d/bashclub-install-backports && grep -q 'Suites: trixie trixie-updates trixie-backports' /etc/apt/sources.list.d/debian.sources && LC_ALL=C apt-cache policy firmware-realtek | grep 'Candidate:' | grep -q '~bpo' && ! LC_ALL=C apt-cache policy openssh-server intel-microcode | grep 'Candidate:' | grep -q '~bpo' && ! dpkg-query -W -f '\${db:Status-Abbrev} \${Package} \${Version}\n' | awk '\$1 == \"ii\" && \$3 ~ /~bpo/ && \$2 !~ /^(linux-|firmware-|bashclub-zfs-kernel-backports)/' | grep -q ."
	else
		check "Linie stable: bashclub-zfs-kernel, nichts aus backports ($fw)" on "dpkg -s bashclub-zfs-kernel | grep -q 'Status: install ok installed' && ! dpkg -s bashclub-zfs-kernel-backports >/dev/null 2>&1 && test ! -e /etc/apt/preferences.d/bashclub-zfs-kernel-backports && ! grep -q backports /etc/apt/sources.list.d/debian.sources && ! dpkg-query -W -f '\${Version}\n' | grep -q '~bpo'"
	fi
	check "Paketquellen: non-free-firmware, bashclub testing ($fw)" on "grep -q 'Components: main non-free-firmware' /etc/apt/sources.list.d/debian.sources && grep -q 'apt.bashclub.org/testing/' /etc/apt/sources.list.d/bashclub.sources && apt-get update -q 2>&1 | grep -q apt.bashclub.org && ! apt-get update -q 2>&1 | grep -qE '^(E|W):'"
	bootpool_checks "$fw"
	# Boot Environments (#11): ein Snapshot je apt-Lauf, Aufbewahrung, Reboot-Guard
	apt_snaps="zfs list -H -t snapshot -o name,org.bashclub:be -d 1 \$(findmnt -n -o SOURCE /) | awk '\$2 == \"apt\"' | wc -l"
	check "APT-Hook: genau ein Snapshot je apt-Lauf ($fw)" on "n=\$($apt_snaps); apt-get install -y -q hello </dev/null >/dev/null 2>&1 && test \$($apt_snaps) = \$((n + 1))"
	check "APT-Hook: Aufbewahrung KEEP_APT ($fw)" on "sed -i 's/^KEEP_APT=.*/KEEP_APT=1/' /etc/bashclub/boot-env.conf && apt-get purge -y -q hello </dev/null >/dev/null 2>&1 && test \$($apt_snaps) = 1 && bashclub-be list | grep -q '@apt-'"
	check "Reboot-Guard: sicher, und blockiert ohne initramfs ($fw)" on "bashclub-be check-reboot && k=\$(linux-version list | linux-version sort | tail -n 1) && mv /boot/initrd.img-\$k /root/initrd.bak && ! bashclub-be check-reboot 2>/dev/null; r=\$?; mv /root/initrd.bak /boot/initrd.img-\$k; test \$r = 0 && test -s /run/bashclub-be/reboot-blocked && bashclub-be check-reboot >/dev/null && test ! -e /run/bashclub-be/reboot-blocked"
	# ZBM startet den höchsten Kernel in /boot: ein zweiter ohne ZFS (z. B. -rt
	# über die Empfehlung wireguard-modules von wireguard-tools) blockiert
	check "Reboot-Guard: blockiert bei Kernel ohne ZFS daneben ($fw)" on "k=\$(linux-version list | head -n 1) && cp /boot/vmlinuz-\$k /boot/vmlinuz-\$k-test && ! bashclub-be check-reboot 2>/dev/null; r=\$?; rm -f /boot/vmlinuz-\$k-test; test \$r = 0 && grep -q -- '-test: kein ZFS-Modul' /run/bashclub-be/reboot-blocked && bashclub-be check-reboot >/dev/null"
	check "Kein zweiter Kernel über Empfehlungen (wireguard-tools) ($fw)" on "test \$(apt-get install -s wireguard-tools | grep -c '^Inst linux-image') = 0"
	check "Fremde Kernel-Varianten gesperrt (apt-Pin: rt, cloud) ($fw)" on "LC_ALL=C apt-cache policy linux-image-rt-amd64 linux-image-cloud-amd64 | grep -c 'Candidate: (none)' | grep -qx 2"
	# Selbst gebautes Kernel-Paket ohne ZFS-Modul (wie aus Backports oder per
	# Datei): der APT-Hook bricht vor dpkg ab, nichts landet in /boot
	check "APT-Hook weist Kernel ohne ZFS-Modul ab ($fw)" on "d=\$(mktemp -d) && mkdir -p \$d/DEBIAN \$d/boot && : >\$d/boot/vmlinuz-9.9.9-test-amd64 && printf 'Package: linux-image-9.9.9-test-amd64\\nVersion: 1\\nArchitecture: all\\nMaintainer: t <t@t>\\nDescription: t\\n' >\$d/DEBIAN/control && dpkg-deb -b \$d /root/k.deb >/dev/null && ! apt-get install -y -q /root/k.deb </dev/null >/root/k.log 2>&1; r=\$?; rm -rf \$d /root/k.deb; test \$r = 0 && grep -q 'kein ZFS-Modul' /root/k.log && test ! -e /boot/vmlinuz-9.9.9-test-amd64 && ! dpkg -s linux-image-9.9.9-test-amd64 >/dev/null 2>&1"
	# Automatische Updates (#15): Pflichtangabe aus der Antwortdatei übernommen
	check "Updates: stündlich, Neustart bei Bedarf 04:30, Debian und apt.bashclub.org ($fw)" on "dpkg -s bashclub-updates | grep -q 'Status: install ok installed' && grep -qx 'REBOOT=window' /etc/bashclub/updates.conf && systemctl is-enabled -q bashclub-reboot.timer && systemctl is-active -q bashclub-reboot.timer && systemctl is-active -q bashclub-updates-apply.service && systemctl cat bashclub-reboot.timer | grep -q 'OnCalendar=\*-\*-\* 04:30:00' && systemctl cat bashclub-reboot.timer | grep -q 'OnCalendar=\*:0/15' && bashclub-updates status | grep -qx 'Aktiv (busy.d): nichts' && test -d /usr/lib/bashclub-updates/busy.d && test -d /etc/bashclub/notify.d && systemctl cat apt-daily-upgrade.timer | grep -q 'OnCalendar=hourly' && grep -q 'site=apt.bashclub.org' /etc/apt/apt.conf.d/52bashclub-updates && /usr/lib/check_mk_agent/local/bashclub-updates | grep -q '^0 '"
	if [ "$fw" = seabios ]; then
		# Neustart bei Bedarf: reboot-required wie nach einem Kernel-Update, der
		# Dienst des Timers startet neu; die Pakete dieses Starts (hello) machen
		# daraus einen Probe-Boot unter BIOS (syslinux, Zustand auf der ESP)
		# REBOOT=window: außerhalb des Fensters (Beginn in 3 h) bleibt es beim
		# Melden, im Fenster (Beginn vor 5 min) wird neu gestartet
		boot=$(on cat /proc/sys/kernel/random/boot_id)
		check "außerhalb des Fensters kein Neustart ($fw)" on "touch /run/reboot-required && sed -i \"s/^REBOOT_CALENDAR=.*/REBOOT_CALENDAR='*-*-* \$(date -d '+3 hours' +%H:%M):00'/\" /etc/bashclub/updates.conf && systemctl start bashclub-reboot.service && test \$(cat /proc/sys/kernel/random/boot_id) = $boot && grep -q . /run/bashclub-updates/reboot-needed"
		on "sed -i \"s/^REBOOT_CALENDAR=.*/REBOOT_CALENDAR='*-*-* \$(date -d '-5 min' +%H:%M):00'/\" /etc/bashclub/updates.conf && systemctl start --no-block bashclub-reboot.service"
		sleep 20
		check "im Fenster Neustart über bashclub-reboot.service ($fw)" rebooted "$boot"
		check "Probe-Boot unter BIOS bestätigt ($fw)" on "$confirmed grep -q 'Probe-Boot: rpool/ROOT/debian startet einmal zur Probe' /var/lib/bashclub-be/last-prepare && grep -q 'bashclub.probe=1' /proc/cmdline && systemctl is-active -q bashclub-be-confirm.service && test \$(zpool get -H -o value bootfs rpool) = rpool/ROOT/debian && ! zfs list -H -o name -d 1 rpool/ROOT | grep -q /fallback-"
	fi
	if [ "$fw" = ovmf ]; then
		# Ruhiger Start: ZBM wartet unsichtbar, Esc öffnet trotzdem das Menü
		on "(sleep 1; systemctl reboot) >/dev/null 2>&1 &"
		sleep 5
		check "Ruhiger Start: Esc in der Wartezeit öffnet das ZBM-Menü ($work/zbm-menu-esc-$fw.ppm)" esc_menu "$work/zbm-menu-esc-$fw.ppm"
		# Speichertest wie aus dem ZBM-Power-Menü: BootNext auf „bashclub memtest“,
		# Neustart; memtest86+ zeichnet einen blauen Bildschirm
		on "efibootmgr -q -n \$(efibootmgr | sed -n 's/^Boot\([0-9A-F]*\)\* bashclub memtest.*/\1/p') && (sleep 2; systemctl reboot) >/dev/null 2>&1 &"
		check "Speichertest startet über shim und GRUB ($work/memtest-$fw.ppm)" memtest "$work/memtest-$fw.ppm"
	fi
}

# Zweiter Pool „rpool“ auf einer dritten Platte (Kopie dieses Systems, wie
# eine Sicherung oder die Platte eines anderen Servers): ZFSBootMenu startet
# trotzdem den Pool dieser Installation, per GUID (UEFI: Datei bashclub/pool
# auf der Start-ESP bzw. Pool auf deren Platte; BIOS: bashclub.pool= in
# syslinux.cfg). Lässt er sich nicht bestimmen, fragt ein Menü. Die Kopie
# startet mit bashclub.test=fremd auf der Kernel-Zeile: so sieht man, welches
# Boot Environment ZFSBootMenu gestartet hat; /etc/bashclub-test-fremd gibt es
# nur in ihrem Root. Wählt man im Menü die Kopie, kommen Kernel und Root aus
# ihr (root=zfs:<guid>/…, das initramfs importiert per GUID). Dazu: eigene
# Hostid je Installation, gleich in /etc/hostid, im Modul (von ZBM) und im
# Label; Probe-Zustand nur auf den ESPs des Boot-Pools (beide Mirror-Platten),
# nicht auf der ESP einer fremden vierten Platte.
# Auswahlmenü des Boot-Pools: Fläche in Palette 0 mit roter Zeile; unter BIOS
# (VGA-Textmodus, 6 Bit je Farbe) nur ungefähr die Farben der Palette;
# fragt bis zu $2 s alle 2 s ab, Bild in $1
pool_menu() {
	for _ in $(seq $(($2 / 2))); do
		screen "$1"
		python3 -c "
import sys; d = open('$1', 'rb').read(); px = d[d.index(b'255\\n') + 4:]
near = lambda i, c: all(abs(px[i + k] - c[k]) <= 8 for k in range(3))
n = len(px) // 3; bg = sum(1 for i in range(0, len(px) - 2, 3) if near(i, (0x2a, 0x2c, 0x30)))
red = sum(1 for i in range(0, len(px) - 2, 3) if near(i, (0xe8, 0x55, 0x3e)))
sys.exit(0 if bg > n // 2 and red > 100 else 1)" 2>/dev/null && return 0
		sleep 2
	done
	return 1
}
bootpool_checks() { # $1: ovmf|seabios
	fw=$1
	guid=$(on zpool get -Hp -o value guid rpool)
	# shellcheck disable=SC2016 # erst auf der VM ausgewertet
	part='$(zpool list -vHPL rpool | awk '"'"'$1 ~ /^\/dev\// {print $1; exit}'"'"')'
	check "Hostid: /etc/hostid = Modul = Kernel-Zeile von ZBM = Label des Pools ($fw)" on "h=\$(hostid) && test \$h != 00000000 && test \$(printf %08x \$(cat /sys/module/spl/parameters/spl_hostid)) = \$h && grep -q spl.spl_hostid=0x\$h /proc/cmdline && test \$(printf %08x \$(zdb -l $part | sed -n 's/^ *hostid: //p' | head -n 1)) = \$h"
	on hostid >"$work/hostid-$fw"
	check "GUID des Boot-Pools auf beiden ESPs, in syslinux.cfg ($fw)" on "for p in $(disk 1)-part1 $(disk 2)-part1; do mount -o ro \$p /mnt || exit 1; grep -qx $guid /mnt/bashclub/pool && grep -q 'APPEND.* bashclub.pool=$guid' /mnt/syslinux/syslinux.cfg; r=\$?; umount /mnt; test \$r = 0 || exit 1; done"
	qm set "$vmid" --scsi3 "$storage:10" >/dev/null
	check "Kopie als zweiter Pool rpool auf der dritten Platte ($fw)" on "for _ in \$(seq 30); do test -e $(disk 3) && break; sleep 1; done; zpool create -f -t fremd -R /mnt/fremd -O mountpoint=none rpool $(disk 3) && zfs snapshot -r rpool@kopie && zfs send -R rpool@kopie | zfs recv -u -F fremd && zfs destroy -r rpool@kopie && zfs destroy -r fremd@kopie && zfs mount fremd/ROOT/debian && touch /mnt/fremd/etc/bashclub-test-fremd && zfs unmount fremd/ROOT/debian && zpool set bootfs=fremd/ROOT/debian fremd && zfs set org.zfsbootmenu:commandline=\"\$(zfs get -H -o value org.zfsbootmenu:commandline rpool/ROOT) bashclub.test=fremd\" fremd/ROOT && zfs inherit -r org.zfsbootmenu:commandline fremd/ROOT/debian && zpool export fremd && test \$(zpool import | grep -c 'pool: rpool') = 1"
	# Neustart, gestartet vom Pool dieser Installation? $1: Bezeichnung
	own_pool() {
		check "$1: Pool dieser Installation gestartet, root= mit GUID ($fw)" on "test \$(zpool get -Hp -o value guid rpool) = $guid && test \$(findmnt -no SOURCE /) = rpool/ROOT/debian && ! grep -q bashclub.test=fremd /proc/cmdline && grep -q 'root=zfs:$guid/ROOT/debian ' /proc/cmdline && test ! -e /etc/bashclub-test-fremd && test \$(zpool import | grep -c 'pool: rpool') = 1"
	}
	boot=$(on cat /proc/sys/kernel/random/boot_id)
	on "(sleep 1; systemctl reboot) >/dev/null 2>&1 &"
	sleep 20
	check "Neustart mit zwei Pools rpool ($fw)" rebooted "$boot"
	own_pool "GUID von der ESP bzw. aus syslinux.cfg"
	if [ "$fw" = ovmf ]; then
		# Ohne Datei: der Pool auf der Platte der Start-ESP
		on "for p in $(disk 1)-part1 $(disk 2)-part1; do mount \$p /mnt && rm -f /mnt/bashclub/pool; umount /mnt; done"
		boot=$(on cat /proc/sys/kernel/random/boot_id)
		on "(sleep 1; systemctl reboot) >/dev/null 2>&1 &"
		sleep 20
		check "Neustart ohne bashclub/pool ($fw)" rebooted "$boot"
		own_pool "Pool auf der Platte der Start-ESP"
		# Nicht bestimmbar (erzwungen mit „ask“): Menü
		menu="for p in $(disk 1)-part1 $(disk 2)-part1; do mount \$p /mnt && echo ask >/mnt/bashclub/pool; umount /mnt; done"
	else
		# syslinux.cfg ohne bashclub.pool (wie vor diesem Stand): BIOS kennt die
		# Start-Platte nicht, zwei Pools rpool: Menü
		menu="for p in $(disk 1)-part1 $(disk 2)-part1; do mount \$p /mnt && sed -i 's/ bashclub.pool=[0-9]*//' /mnt/syslinux/syslinux.cfg; umount /mnt; done"
	fi
	# Das Menü listet nach GUID sortiert: Nummern dieser Installation und der Kopie
	other=$(on "zpool import | sed -n 's/^ *id: //p'")
	key=$(printf '%s\n' "$guid" "$other" | sort | grep -nx "$guid" | cut -d: -f1)
	okey=$(printf '%s\n' "$guid" "$other" | sort | grep -nx "$other" | cut -d: -f1)
	on "$menu"
	on "(sleep 1; systemctl reboot) >/dev/null 2>&1 &"
	sleep 10
	check "Auswahlmenü der Pools sichtbar ($work/bootpool-menu-$fw.ppm)" pool_menu "$work/bootpool-menu-$fw.ppm" 240
	# Bewusst die Kopie: Kernel (bashclub.test=fremd aus ihrem BE) und Root
	# (GUID, Datei nur in ihr) aus der Kopie, das Original bleibt liegen
	qm sendkey "$vmid" "$okey" >/dev/null 2>&1
	qm sendkey "$vmid" ret >/dev/null 2>&1
	check "Start der Kopie nach der Auswahl ($fw)" reachable
	check "Kopie gewählt: Kernel und Root aus der Kopie, root= mit ihrer GUID ($fw)" on "test \$(zpool get -Hp -o value guid rpool) = $other && grep -q 'root=zfs:$other/ROOT/debian ' /proc/cmdline && grep -q bashclub.test=fremd /proc/cmdline && test -e /etc/bashclub-test-fremd && test \$(findmnt -no SOURCE /) = rpool/ROOT/debian && test \$(zpool import | sed -n 's/^ *id: //p') = $guid"
	echo "INFO   fehlgeschlagene Units in der Kopie: $(on "systemctl --failed --no-legend --plain | awk '{print \$1}' | tr '\n' ' '")"
	on "(sleep 1; systemctl reboot) >/dev/null 2>&1 &"
	sleep 10
	check "Auswahlmenü nach dem Start der Kopie ($work/bootpool-menu2-$fw.ppm)" pool_menu "$work/bootpool-menu2-$fw.ppm" 240
	qm sendkey "$vmid" "$key" >/dev/null 2>&1
	qm sendkey "$vmid" ret >/dev/null 2>&1
	check "Start nach der Auswahl ($fw)" reachable
	own_pool "Auswahl im Menü"
	check "bashclub-zbm-update stellt GUID auf den ESPs wieder her ($fw)" on "bashclub-zbm-update >/dev/null && for p in $(disk 1)-part1 $(disk 2)-part1; do mount -o ro \$p /mnt || exit 1; grep -qx $guid /mnt/bashclub/pool && grep -q 'bashclub.pool=$guid' /mnt/syslinux/syslinux.cfg; r=\$?; umount /mnt; test \$r = 0 || exit 1; done"
	# Probe-Zustand: ZBM liest und schreibt bashclub/probe nur auf den ESPs der
	# Platten des Boot-Pools, dort auf allen. Zustand „Versuch 1“ nur auf der
	# zweiten Mirror-Platte, die erste ohne; eine vierte Platte mit ESP und
	# fremdem Zustand (Versuch 0). Erwartet: beide Mirror-ESPs „failed“, die
	# fremde unverändert. bashclub-be confirm bleibt für diesen Start gesperrt
	# (räumte den Zustand sonst ab); der fremde Zustand bleibt danach liegen
	# (auch die späteren Probe-Boots müssen ihn übergehen)
	fremd='rpool/ROOT/fremd|rpool/ROOT/fremd|0|600'
	qm set "$vmid" --scsi4 "$storage:1" >/dev/null
	check "vierte Platte mit ESP und fremdem Probe-Zustand ($fw)" on "for _ in \$(seq 30); do test -e $(disk 4) && break; sleep 1; done; command -v mkfs.vfat >/dev/null || apt-get install -y -q dosfstools </dev/null >/dev/null 2>&1; printf 'label: gpt\\nsize=200M, type=C12A7328-F81F-11D2-BA4B-00A0C93EC93B\\n' | sfdisk -q $(disk 4) && udevadm settle && mkfs.vfat $(disk 4)-part1 >/dev/null && mount $(disk 4)-part1 /mnt && mkdir -p /mnt/bashclub && echo '$fremd' >/mnt/bashclub/probe; r=\$?; umount /mnt; exit \$r"
	check "Probe-Zustand nur auf der zweiten Mirror-ESP, confirm gesperrt ($fw)" on "mount $(disk 1)-part1 /mnt && rm -f /mnt/bashclub/probe; umount /mnt && mount $(disk 2)-part1 /mnt && echo 'rpool/ROOT/debian|rpool/ROOT/debian|1|600' >/mnt/bashclub/probe; r=\$?; umount /mnt; test \$r = 0 && systemctl mask -q bashclub-be-confirm.service"
	boot=$(on cat /proc/sys/kernel/random/boot_id)
	on "(sleep 1; systemctl reboot) >/dev/null 2>&1 &"
	sleep 20
	check "Neustart mit Probe-Zustand ($fw)" rebooted "$boot"
	check "Probe-Zustand auf beiden Mirror-ESPs fortgeschrieben, fremde ESP unberührt ($fw)" on "for p in $(disk 1)-part1 $(disk 2)-part1; do mount -o ro \$p /mnt || exit 1; grep -qx 'rpool/ROOT/debian|rpool/ROOT/debian|failed|600' /mnt/bashclub/probe; r=\$?; umount /mnt; test \$r = 0 || exit 1; done; mount -o ro $(disk 4)-part1 /mnt && grep -qx '$fremd' /mnt/bashclub/probe; r=\$?; umount /mnt; exit \$r"
	check "Probe-Zustand der Mirror-ESPs entfernt, confirm wieder an ($fw)" on "for p in $(disk 1)-part1 $(disk 2)-part1; do mount \$p /mnt && rm -f /mnt/bashclub/probe; umount /mnt; done; systemctl unmask -q bashclub-be-confirm.service && ! bashclub-be status 2>/dev/null | grep -q 'Rückfall'"
}

part_secureboot() {
	echo "== 3. Secure Boot ohne bashclub-Schlüssel: Einschreiben aus dem Assistenten"
	fresh_vm ovmf
	qm set "$vmid" --delete efidisk0 >/dev/null
	qm set "$vmid" --efidisk0 "$storage:1,efitype=4m,pre-enrolled-keys=1" >/dev/null
	qm start "$vmid"
	# Frage „Jetzt einschreiben?“ abwarten, mit Ja (vorausgewählt) beantworten;
	# MokManager über die serielle Konsole bedienen (Passwort wie im Installer)
	check "Frage zum Einschreiben sichtbar ($work/secureboot.ppm)" wizard "$work/secureboot.ppm"
	python3 "$tests/mokenroll.py" "$vmid" bashclub "$work/mok-serial.log" >"$work/mok.out" 2>&1 &
	enroll=$!
	sleep 2
	qm sendkey "$vmid" ret
	check "MokManager bedient" wait "$enroll"
	check "Schlüssel eingeschrieben, ZFS-Modul geladen" sh -c "python3 '$tests/serial-run.py' '$vmid' \
		'sudo mokutil --test-key /usr/share/bashclub-install/mok.der; sudo mokutil --sb-state; lsmod | grep -c ^zfs' 400 \
		| tee /dev/stderr | grep -q 'is already enrolled'"
}

part_network() {
	echo "== 4. Netz im Live-System"
	fresh_vm ovmf
	qm start "$vmid"
	# serial-run.py wartet selbst auf die Anmeldung; die Anmeldung ist oft
	# schneller als NetworkManagers DHCP, deshalb erst auf das Netz warten
	check "DHCP lesen, feste Adresse, zurück zu DHCP, WLAN" sh -c "python3 '$tests/serial-run.py' '$vmid' \
		'for i in \$(seq 60); do curl -fsS -o /dev/null http://$web:$port/ && break; sleep 2; done; curl -fsS http://$web:$port/live-network.py | sudo PYTHONPATH=/usr/share/bashclub-install python3 - 10.91.0.152/24 10.91.0.1 http://10.91.0.20:3142' 900 \
		| tee /dev/stderr | grep -q NETZ-OK"
}

part_update() {
	echo "== 6. Update: vorige testing-ISO installieren, dann die Pakete dieses Builds"
	fresh_vm ovmf "$previous"
	cmdline="boot=live components noprompt locales=de_DE.UTF-8 keyboard-layouts=de console=ttyS0,115200 console=tty0 bashclub.config=http://$web:$port/install-update.yaml"
	qm set "$vmid" --args "-kernel $work/previous/vmlinuz -initrd $work/previous/initrd.img -append '$cmdline'" >/dev/null
	qm start "$vmid"
	check "Installation mit der vorigen ISO endet mit Ausschalten" stopped 240
	qm set "$vmid" --delete args >/dev/null
	qm set "$vmid" --ide2 none,media=cdrom --boot "order=scsi1;scsi2" >/dev/null
	qm start "$vmid"
	check "vorige Installation erreichbar" reachable
	on "dpkg-query -W 'bashclub-*' 2>/dev/null; bashclub-zbm-update --list 2>/dev/null" | sed 's/^/       vorher: /'
	on "mkdir -p /root/update"
	# Eigener Wert eines Parameters des ruhigen Starts (bleibt beim Update)
	on "zfs set org.zfsbootmenu:commandline='quiet splash loglevel=7' rpool/ROOT && zfs inherit org.bashclub:quiet-boot rpool/ROOT"
	# Das bestehende System ist auf der Linie stable: Metapaket und Module der
	# Linie aktuell (schließen sich mit stable aus, Kernel aus Backports) nicht
	stable_abi=$(dpkg-deb -f "$debs"/bashclub-zfs-kernel_*.deb Depends | tr ',' '\n' |
		sed -n 's/^ *openzfs-zfs-modules-\([^ ]*\).*/\1/p')
	rm -rf "$work/update-debs" && mkdir "$work/update-debs"
	for d in "$debs"/*.deb; do
		case $(basename "$d") in
		bashclub-zfs-kernel-backports_*) continue ;;
		openzfs-zfs-modules-"$stable_abi"_*) ;;
		openzfs-zfs-modules-*) continue ;;
		esac
		ln -s "$d" "$work/update-debs/"
	done
	# shellcheck disable=SC2086
	scp $ssh_opts -q "$work/update-debs"/*.deb "root@$installed:/root/update/"
	# Ohne Terminal: Rückfragen von dpkg (Konfigurationsdateien) ließen das Update
	# scheitern; erkannt an der Auswahl „[default=N]“ bzw. „[Vorgabe=N]“, nicht am
	# Wort „Konfigurationsdatei“ (steht auch in „Neue Version … wird installiert“)
	# Zeitplan der vorigen Installation (älter: 04:00, ab Build 34 stündlich)
	cal=$(on "systemctl cat apt-daily-upgrade.timer | sed -n 's/^OnCalendar=\\(..*\\)/\\1/p' | tail -n 1")
	check "Pakete dieses Builds per apt, ohne Rückfragen" on "apt-get update -q >/dev/null 2>&1; apt-get install -y -q /root/update/*.deb </dev/null >/root/update.log 2>&1; r=\$?; tail -3 /root/update.log; ! grep -q -e 'default=N' -e 'Vorgabe=N' /root/update.log && exit \$r"
	check "QEMU-Gastagent nach dem Update ohne Neustart aktiv, antwortet dem Host" guest_agent
	check "alle Pakete in der Version dieses Builds" on "for d in /root/update/*.deb; do p=\$(dpkg-deb -f \$d Package); test \"\$(dpkg-query -W -f '\${Version}' \$p)\" = \"\$(dpkg-deb -f \$d Version)\" || { echo \$p; exit 1; }; done"
	check "ZBM auf beiden ESPs aktuell, Dateien gehören den Paketen" on "test \$(bashclub-zbm-update --list | grep -c ': aktuell') = 2 && ! ls /usr/local/sbin/bashclub-* 2>/dev/null && test \$(dpkg-divert --listpackage /etc/issue) = bashclub-branding-default && dpkg -S /etc/update-motd.d/20-bashclub >/dev/null"
	# Ruhiger Start auf bestehenden Systemen: bashclub-base ergänzt die
	# Kernel-Zeile einmal, ein eigener Wert (loglevel=7 vor dem Update) bleibt
	check "Ruhiger Start nach dem Update: Kernel-Zeile ergänzt, eigener Wert behalten, Marke gesetzt" on "zfs get -H -o value org.zfsbootmenu:commandline rpool/ROOT | grep -qx 'quiet splash loglevel=7 vt.global_cursor_default=0' && test \$(zfs get -H -o value org.bashclub:quiet-boot rpool/ROOT) = 1"
	boot=$(on cat /proc/sys/kernel/random/boot_id)
	on "(sleep 1; systemctl reboot) >/dev/null 2>&1 &"
	sleep 20
	check "Neustart nach dem Update" rebooted "$boot"
	check "QEMU-Gastagent nach dem Neustart aktiv (udev), antwortet dem Host" guest_agent
	check "Ruhiger Start nach dem Update: Kernel-Zeile wirkt" on "grep -q 'vt.global_cursor_default=0' /proc/cmdline"
	check "Nach dem Update: bashclub-updates behält den Zeitplan (${cal:-?}, Neustart bei Bedarf)" on "test -n '$cal' && dpkg -s bashclub-updates | grep -q 'Status: install ok installed' && grep -qx 'REBOOT=window' /etc/bashclub/updates.conf && systemctl is-active -q bashclub-reboot.timer bashclub-updates-apply.service && systemctl cat apt-daily-upgrade.timer | sed -n 's/^OnCalendar=\\(..*\\)/\\1/p' | tail -n 1 | grep -qxF '$cal'"
	backup=$(on "efibootmgr | sed -n 's/^Boot\\([0-9A-F]*\\)\\* bashclub 1 (vorige Version).*/\\1/p'")
	if [ -n "$backup" ]; then
		on "efibootmgr -q -n $backup && (sleep 1; systemctl reboot) >/dev/null 2>&1 &"
		sleep 20
		check "Start über „bashclub 1 (vorige Version)“" booted_from "$backup"
	else
		echo "       (kein Rückfall-Eintrag: ZBM der vorigen ISO und dieses Builds gleich)"
	fi
}

# Probe-Boot mit Rückfall (bashclub-be reboot, ZBM-Hooks), Watchdog i6300esb
# Farben im GRUB-Bild an zwei Stellen, links unten (15 % / 75 %) und am
# linken Rand (5 % / 50 %): Menü "2a2c30 2a2c30", Editor-Kasten
# "000000 2a2c30"; ein startender Kernel, Memtest oder ein Neustart sieht
# anders aus (nur links unten schwarz reicht deshalb nicht). $1: Bild
grub_spot() {
	screen "${1:-$work/grub.ppm}"
	sleep 1
	python3 -c "
d = open('${1:-$work/grub.ppm}', 'rb').read().split(b'\\n', 3); w, h = map(int, d[1].split())
px = lambda x, y: '%02x%02x%02x' % tuple(d[3][(int(h * y) * w + int(w * x)) * 3:][:3])
print(px(0.15, 0.75), px(0.05, 0.5))" 2>/dev/null
}
# Im GRUB-Menü der ISO (Zeitlimit 5 s) den ersten Eintrag bearbeiten und die
# Antwortdatei anhängen: unter Secure Boot gibt es keinen Direktstart des
# Kernels (-kernel), nur shim → signiertes GRUB
# Hat jemand install-sb.yaml geholt (Protokoll des Webservers)? Setzt fetched
fetched() {
	fetched=no
	for _ in $(seq 60); do
		grep -q 'GET /install-sb.yaml' "$work/httpd.log" && { fetched=yes; return; }
		sleep 5
	done
}
grub_config() { # $1: URL der Antwortdatei, $2: Eintrag (0 = erster, 1 = „neue Hardware“)
	# Auf das Menü warten (die Zeit bis dahin schwankt nach MokManager);
	# home hält den Countdown an und bleibt auf dem ersten Eintrag (up sprang
	# vom ersten auf den letzten, Memtest). Erst dann e: zu früh gedrückt landen die
	# folgenden Zeichen im Menü, c öffnet dort die Kommandozeile
	# Messwerte in grub-spot.log (je Versuch angehängt): Menü 2a2c30 (steht nur 5 s), Editor 000000
	echo "== $(date +%T) grub_config $1" >>"$work/grub-spot.log"
	for _ in $(seq 150); do
		qm sendkey "$vmid" home >/dev/null 2>&1
		spot=$(grub_spot)
		echo "$(date +%T) $spot" >>"$work/grub-spot.log"
		[ "$spot" = "2a2c30 2a2c30" ] && break
	done
	qm sendkey "$vmid" home
	for _ in $(seq "${2:-0}"); do qm sendkey "$vmid" down; done
	qm sendkey "$vmid" e
	for _ in $(seq 10); do
		spot=$(grub_spot)
		echo "$(date +%T) $spot (e)" >>"$work/grub-spot.log"
		[ "$spot" = "000000 2a2c30" ] && break
	done
	# Erste Zeile ist setparams, dann eine leere, dann linux
	qm sendkey "$vmid" down
	qm sendkey "$vmid" down
	qm sendkey "$vmid" ctrl-e
	printf ' bashclub.config=%s\n' "$1" | fold -w1 | while IFS= read -r c; do
		case $c in
		[a-z0-9]) k=$c ;;
		' ') k=spc ;;
		.) k="dot" ;;
		/) k=slash ;;
		:) k=shift-semicolon ;;
		=) k=equal ;;
		-) k=minus ;;
		_) k=shift-minus ;;
		*) echo "grub_config: Zeichen $c nicht abgebildet" >&2; exit 1 ;;
		esac
		qm sendkey "$vmid" "$k"
	done
	sleep 1
	# Je Versuch ein Bild: zeigt, ob der Text im Editor oder im Menü landete
	# (Hotkeys d, e, g, m, k, f starten dort Einträge)
	n=$(grep -c '^== ' "$work/grub-spot.log")
	spot=$(grub_spot "$work/grub-edit-$n.ppm")
	echo "$(date +%T) $spot (eingetippt)" >>"$work/grub-spot.log"
	# Kein Editor mehr (etwa Neustart nach MokManager mitten im Tippen):
	# Fehlschlag melden, der Aufrufer setzt zurück
	[ "$spot" = "000000 2a2c30" ] || return 1
	qm sendkey "$vmid" f10
}

# Secure Boot (Microsoft-Schlüssel, bashclub-Schlüssel aus dem ISO-Menü):
# Installation, Start über shim → ZBM → Debian-Kernel, Probe-Boot mit kexec
# unter Lockdown (VM 9260)
part_sbprobe() {
	echo "== 8. Secure Boot: Installation und Probe-Boot (shim → ZBM → kexec unter Lockdown)"
	sb_entry=0
	if [ "${SB_LINE:-stable}" = current ] && [ -n "$bpo" ]; then
		sb_entry=1
		echo "== Eintrag „neue Hardware“ (Kernel aktuell, backports)"
	fi
	fresh_vm ovmf
	qm set "$vmid" --delete efidisk0 >/dev/null
	qm set "$vmid" --efidisk0 "$storage:1,efitype=4m,pre-enrolled-keys=1" >/dev/null
	qm set "$vmid" --watchdog model=i6300esb,action=reset >/dev/null
	qm start "$vmid"
	for _ in $(seq 15); do
		sleep 1
		qm sendkey "$vmid" k >/dev/null 2>&1
	done
	check "Schlüssel aus dem ISO-Menü vorgemerkt ($work/sb-mok.ppm)" wizard "$work/sb-mok.ppm"
	python3 "$tests/mokenroll.py" "$vmid" bashclub "$work/sb-mok-serial.log" >"$work/sb-mok.out" 2>&1 &
	enroll=$!
	sleep 2
	qm sendkey "$vmid" ret
	check "MokManager bedient" wait "$enroll"
	# Der erste Versuch nach MokManager scheiterte in den Läufen 28 und 29:
	# nach dem Eintippen kein Editor mehr (Neustart). Ursache: der TCO-
	# Watchdog (q35), den das Live-System des Menüwegs k am Laufen hielt,
	# überstand den Neustart und setzte die VM ~60 s später zurück; die ISO
	# lädt iTCO_wdt deshalb nicht mehr (grub.cfg). Der erste Versuch muss
	# klappen; die Wiederholungen bleiben, damit der Rest weiterläuft
	: >"$work/grub-spot.log"
	try1=no
	for try in 1 2 3; do
		if grub_config "http://$web:$port/install-sb.yaml" "$sb_entry"; then
			fetched
			[ "$fetched" = yes ] && { [ "$try" = 1 ] && try1=yes; break; }
			why="nicht abgeholt"
		else
			why="Editor nach dem Tippen weg"
		fi
		screen "$work/sb-try-$try.ppm"
		echo "       Antwortdatei nicht übergeben (Versuch $try: $why), VM zurückgesetzt"
		qm reset "$vmid"
	done
	check "Antwortdatei im ersten GRUB-Versuch nach MokManager übergeben" test "$try1" = yes
	check "Installation unter Secure Boot endet mit Ausschalten" stopped 600
	qm set "$vmid" --ide2 none,media=cdrom --boot "order=scsi1;scsi2" >/dev/null
	qm start "$vmid"
	check "installiertes System erreichbar (shim → ZBM → Kernel)" reachable
	check "Secure Boot an, Lockdown, ZFS-Modul geladen" on "mokutil --sb-state | grep -q 'SecureBoot enabled' && grep -q '\[integrity\]\|\[confidentiality\]' /sys/kernel/security/lockdown && lsmod | grep -q ^zfs"
	if [ "$sb_entry" = 1 ]; then
		check "Secure Boot mit Linie aktuell: Kernel aus Backports, bashclub-zfs-kernel-backports" on "dpkg -s linux-image-\$(uname -r) | grep -q '^Version: .*~bpo' && dpkg -s bashclub-zfs-kernel-backports | grep -q 'Status: install ok installed' && modinfo -F signer zfs | grep -q bashclub"
	fi
	on "sed -i 's/^WATCHDOG_SEC=.*/WATCHDOG_SEC=90/' /etc/bashclub/boot-env.conf"
	on "apt-get install -y -q hello </dev/null >/dev/null 2>&1"
	boot=$(on cat /proc/sys/kernel/random/boot_id)
	on "(sleep 1; systemctl reboot) >/dev/null 2>&1 &"
	sleep 20
	check "Neustart zur Probe unter Secure Boot" rebooted "$boot"
	check "Probe unter Secure Boot bestätigt (kexec unter Lockdown)" on "$confirmed grep -q 'bashclub.probe=1' /proc/cmdline && systemctl is-active -q bashclub-be-confirm.service && test \$(zpool get -H -o value bootfs rpool) = rpool/ROOT/debian && mokutil --sb-state | grep -q 'SecureBoot enabled'"
}

# Gemeinsamer Anfang der Probe-Boot-Teile: Installation mit Watchdog
# i6300esb, kurzes festes Probe-Fenster (90 s) für die Tests
probe_vm() { # $1: Antwortdatei
	fresh_vm ovmf
	qm set "$vmid" --watchdog model=i6300esb,action=reset >/dev/null
	cmdline="boot=live components noprompt locales=de_DE.UTF-8 keyboard-layouts=de console=ttyS0,115200 console=tty0 bashclub.config=http://$web:$port/$1"
	qm set "$vmid" --args "-kernel $work/vmlinuz -initrd $work/initrd.img -append '$cmdline'" >/dev/null
	qm start "$vmid"
	check "Installation endet mit Ausschalten" stopped 240
	qm set "$vmid" --delete args >/dev/null
	qm set "$vmid" --ide2 none,media=cdrom --boot "order=scsi1;scsi2" >/dev/null
	qm start "$vmid"
	check "installiertes System erreichbar" reachable
	check "Probe-Fenster auto aus gemessener Startdauer (120–900 s)" on "$confirmed test -s /var/lib/bashclub-be/boot-times && bashclub-be status | grep -E 'Probe-Fenster: [0-9]+ s \\(WATCHDOG_SEC=auto' && w=\$(bashclub-be status | sed -n 's/^Probe-Fenster: \\([0-9]*\\) s.*/\\1/p') && test \$w -ge 120 && test \$w -le 900"
	check "Prüf-Frist auto aus gemessener Startdauer (120–300 s)" on "f=\$(bashclub-be status | sed -n 's/^Prüfungen vor der Bestätigung:.*(Frist \\([0-9]*\\) s, PROBE_CHECK_WAIT=auto)/\\1/p') && test \$f -ge 120 && test \$f -le 300"
	on "sed -i 's/^WATCHDOG_SEC=.*/WATCHDOG_SEC=90/' /etc/bashclub/boot-env.conf"
	check "ZBM mit Probe-Boot, Bestätigung und Vorbereitung aktiv" on "grep -qx probe-boot /usr/lib/bashclub-zfsbootmenu/features && systemctl is-enabled -q bashclub-be-confirm.service && systemctl is-active -q bashclub-be-prepare.service"
}

# Probe-Boot mit Erfolg und Rückfall bei Kernel-Panic (VM 9258)
part_probe() {
	echo "== 7a. Probe-Boot: Bestätigung, Rückfall bei Panic"
	probe_vm install-probe.yaml

	# 1. Erfolg: Änderung (Snapshot dieses Starts), normaler Neustart ohne
	# bashclub-be: das Herunterfahren bereitet die Probe vor
	on "apt-get install -y -q hello </dev/null >/dev/null 2>&1"
	boot=$(on cat /proc/sys/kernel/random/boot_id)
	on "(sleep 1; systemctl reboot) >/dev/null 2>&1 &"
	sleep 20
	check "Neustart zur Probe (systemctl reboot)" rebooted "$boot"
	check "Probe beim Herunterfahren vorbereitet: Rückfall-BE geklont" on "grep -q 'Probe-Boot: rpool/ROOT/debian startet einmal zur Probe' /var/lib/bashclub-be/last-prepare"
	check "Probe-Start: Kernel-Zeile mit bashclub.probe=1, Watchdog-Treiber gesperrt" on "grep -q 'bashclub.probe=1' /proc/cmdline && grep -q 'modprobe.blacklist=i6300esb' /proc/cmdline"
	# Dauerhaftes Journal: /var/log/journal auf rpool/var/log, flush erst nach zfs-mount
	check "Journal des vorigen Starts lesbar (journalctl -b -1), auf rpool/var/log, höchstens 1 GiB" on "test -n \"\$(journalctl -b -1 -q -n 1 --no-pager)\" && test \$(findmnt -no SOURCE /var/log) = rpool/var/log && test -d /var/log/journal/\$(cat /etc/machine-id) && systemctl show -P After systemd-journal-flush.service | grep -qw zfs-mount.service && systemd-analyze cat-config systemd/journald.conf | grep -qx 'SystemMaxUse=1G'"
	check "Probe bestätigt: rpool/ROOT/debian läuft und ist bootfs, Zustand und Rückfall-BE gelöscht, Snapshot vor dem Update bleibt" on "$confirmed systemctl is-active -q bashclub-be-confirm.service && test \$(findmnt -no SOURCE /) = rpool/ROOT/debian && test \$(zpool get -H -o value bootfs rpool) = rpool/ROOT/debian && bashclub-be status | grep -q 'Probe: keine' && ! zfs list -H -o name -d 1 rpool/ROOT | grep -q '/fallback-' && zfs list -H -t snapshot -o name rpool/ROOT/debian | grep -q '@apt-'"
	check "Watchdog-Treiber nach der Bestätigung geladen" on "lsmod | grep -q ^i6300esb"
	boot=$(on cat /proc/sys/kernel/random/boot_id)
	sleep 105
	check "kein Watchdog-Reset nach der Bestätigung (105 s > 90 s)" sh -c "test \"\$(timeout 30 ssh $ssh_opts root@$installed cat /proc/sys/kernel/random/boot_id)\" = '$boot'"

	# 2. Kernel-Panic im neuen Stand (init=/bin/false nur für rpool/ROOT/debian)
	on "zfs set org.zfsbootmenu:commandline=\"\$(zfs get -H -o value org.zfsbootmenu:commandline rpool/ROOT) init=/bin/false\" rpool/ROOT/debian && bashclub-be snapshot >/dev/null"
	on "(sleep 1; bashclub-be reboot >/root/reboot-2.log 2>&1) >/dev/null 2>&1 &"
	# Ruhiger Start: der Rückfall ist immer sichtbar (Hinweis von ZFSBootMenu)
	check "Rückfall sichtbar: Hinweis in ZFSBootMenu ($work/probe-notice.ppm)" red_notice "$work/probe-notice.ppm" 240
	check "Rückfall nach Kernel-Panic: fallback-BE läuft, Fehlschlag gemeldet" sh -c "reachable() { for _ in \$(seq 90); do timeout 30 ssh $ssh_opts root@$installed true 2>/dev/null && return 0; sleep 5; done; return 1; }; reachable && timeout 600 ssh $ssh_opts root@$installed '$confirmed findmnt -no SOURCE / | grep -q /fallback- && test \$(zpool get -H -o value bootfs rpool) = \$(findmnt -no SOURCE /) && test -s /var/lib/bashclub-be/probe-failed && systemctl is-failed -q bashclub-be-confirm.service'"
	check "Journal nach dem Rückfall vollständig: frühere Starts und die Probe lesbar" on "test \$(journalctl --list-boots -q --no-pager | wc -l) -ge 3 && journalctl -b -1 -q --no-pager | grep -q 'Probe-Boot bestätigt'"
	check "Rückfall gemeldet: motd, Anmeldebildschirm (issue.d), Checkmk CRIT" on "run-parts /etc/update-motd.d | grep -q 'bashclub-be ack' && grep -q 'bashclub-be status' /etc/issue.d/bashclub-be.issue && /usr/lib/check_mk_agent/local/bashclub-be | grep -q '^2 '"
	on "bashclub-be status; bashclub-be list" | sed 's/^/       /'
}

# Rückfall bei Hänger (Watchdog), Quittieren, Weiterarbeiten im Rückfall-BE
# (VM 9259, parallel zu 9258)
part_hang() {
	echo "== 7b. Probe-Boot: Rückfall bei Hänger (Watchdog), danach Probe aus dem Rückfall-BE"
	probe_vm install-probe2.yaml

	# 3. Hänger ohne Panic (emergency.target, kein SSH): Watchdog setzt zurück
	on "zfs set org.zfsbootmenu:commandline=\"\$(zfs get -H -o value org.zfsbootmenu:commandline rpool/ROOT) systemd.unit=emergency.target\" rpool/ROOT/debian && bashclub-be snapshot >/dev/null"
	boot=$(on cat /proc/sys/kernel/random/boot_id)
	on "(sleep 1; bashclub-be reboot >/root/reboot-3.log 2>&1) >/dev/null 2>&1 &"
	sleep 20
	check "Rückfall nach Hänger (Watchdog 90 s): fallback-BE läuft" sh -c "for _ in \$(seq 120); do timeout 30 ssh $ssh_opts root@$installed true 2>/dev/null && break; sleep 5; done; timeout 600 ssh $ssh_opts root@$installed '$confirmed test \$(cat /proc/sys/kernel/random/boot_id) != $boot && findmnt -no SOURCE / | grep -q /fallback- && grep -q \"Probe von rpool/ROOT/debian nicht bestätigt\" /var/lib/bashclub-be/probe-failed'"
	check "Rückfall quittiert: Meldungen weg, Checkmk OK" on "bashclub-be ack >/dev/null && ! run-parts /etc/update-motd.d | grep -q 'bashclub-be ack' && test ! -e /etc/issue.d/bashclub-be.issue && /usr/lib/check_mk_agent/local/bashclub-be | grep -q '^0 '"

	# 4. Nach dem Rückfall weitergearbeitet, dann Probe aus dem Rückfall-BE:
	# es bleibt (nie mit den alten Rückfall-BEs aufgeräumt) und ist danach
	# der Hauptstand
	cur=$(on "findmnt -no SOURCE /")
	on "bashclub-be snapshot >/dev/null"
	boot=$(on cat /proc/sys/kernel/random/boot_id)
	on "(sleep 1; systemctl reboot) >/dev/null 2>&1 &"
	sleep 20
	check "Neustart zur Probe aus dem Rückfall-BE" rebooted "$boot"
	check "Probe aus dem Rückfall-BE bestätigt: läuft weiter, ist bootfs, nicht mehr als Rückfall markiert" on "$confirmed test \$(findmnt -no SOURCE /) = $cur && test \$(zpool get -H -o value bootfs rpool) = $cur && test \$(zfs get -H -o value org.bashclub:be $cur) = - && test \$(zfs list -H -o name,org.bashclub:be -d 1 rpool/ROOT | grep -c fallback\$) = 0"

	# 5. Kein Netz im neuen Stand (Verbindung startet nicht mehr): die
	# Netzprüfung hält die Bestätigung zurück, nach PROBE_CHECK_WAIT
	# (hier 60 s) Neustart ins Rückfall-BE, das wieder Netz hat
	cur=$(on "findmnt -no SOURCE /")
	on "sed -i 's/^PROBE_CHECK_WAIT=.*/PROBE_CHECK_WAIT=60/' /etc/bashclub/boot-env.conf && bashclub-be ack >/dev/null && bashclub-be check-probe >/dev/null && bashclub-be snapshot >/dev/null"
	on "for c in \$(nmcli -g UUID connection show); do nmcli connection modify \$c connection.autoconnect no; done"
	boot=$(on cat /proc/sys/kernel/random/boot_id)
	on "(sleep 1; systemctl reboot) >/dev/null 2>&1 &"
	sleep 20
	check "Kein Netz in der Probe: nach 60 s Rückfall-BE mit Netz, Grund gemeldet" sh -c "for _ in \$(seq 120); do timeout 30 ssh $ssh_opts root@$installed true 2>/dev/null && break; sleep 5; done; timeout 600 ssh $ssh_opts root@$installed '$confirmed test \$(cat /proc/sys/kernel/random/boot_id) != $boot && test \$(findmnt -no SOURCE /) != $cur && findmnt -no SOURCE / | grep -q /fallback- && grep -q \"10-network: kein Default-Gateway\" /var/lib/bashclub-be/probe-failed && test ! -e /var/log/bashclub-be/probe-check-failed'"
	on "bashclub-be status; bashclub-be list" | sed 's/^/       /'
}

mkdir -p "$work/mnt" "$work/www"
rm -f "$work/hostid-ovmf" "$work/hostid-seabios"
cp "$tests/live-network.py" "$work/www/"
cp "$iso" /var/lib/vz/template/iso/
mount -o loop,ro "$iso" "$work/mnt" || exit 1
cp "$work/mnt/live/vmlinuz" "$work/mnt/live/initrd.img" "$work/"
rm -f "$work/vmlinuz2" "$work/initrd2.img"
# Kernel-Linie aktuell (bashclub-os#42): zweiter Kernel und Einträge
# „neue Hardware“ und Wiederherstellung in beiden Bootmenüs (GRUB, isolinux)
iso_failed=0
if [ -f "$work/mnt/live/vmlinuz2" ]; then
	bpo=yes
	cp "$work/mnt/live/vmlinuz2" "$work/mnt/live/initrd2.img" "$work/"
	for cfg in boot/grub/grub.cfg isolinux/live.cfg; do
		# ohne Kommentare (grub.cfg erklärt die Linien und Blöcke im Kopf)
		grep -v '^[[:space:]]*#' "$work/mnt/$cfg" >"$work/menu.cfg"
		if [ "$(grep -c '/live/vmlinuz2' "$work/menu.cfg")" = 3 ] && [ "$(grep -c 'bashclub.kernel=current' "$work/menu.cfg")" = 2 ] &&
			! grep -q 'BACKPORTS-\(BEGIN\|END\)' "$work/mnt/$cfg"; then
			echo "OK     ISO: Einträge der Linie aktuell in $cfg"
		else
			echo "FEHLER ISO: Einträge der Linie aktuell in $cfg"
			iso_failed=$((iso_failed + 1))
		fi
	done
	for f in "$work"/mnt/live/vmlinuz-* "$work"/mnt/live/initrd.img-*; do
		[ -e "$f" ] || continue
		echo "FEHLER ISO: Kernel mit Versionsnamen in /live: $(basename "$f")"
		iso_failed=$((iso_failed + 1))
	done
else
	echo "== ISO ohne Kernel-Linie aktuell (/live/vmlinuz2 fehlt)"
fi
umount "$work/mnt"
# Update-Teil: Pakete dieses Builds (debs/ neben der ISO) und die vorige testing-ISO
debs=$(dirname "$iso")/debs
previous=""
if want update && ls "$debs"/*.deb >/dev/null 2>&1; then
	previous=/var/lib/vz/template/iso/bashclub-previous-testing.iso
	# bashclub-debian-…: Name bis 2026-10-25, bis zur ersten ISO unter neuem Namen
	if curl -fsS -o "$previous" "https://repo.bashclub.org/iso/testing/$PRODUCT_SLUG-trixie-latest-amd64.iso" ||
		curl -fsS -o "$previous" "https://repo.bashclub.org/iso/testing/bashclub-debian-trixie-latest-amd64.iso"; then
		mkdir -p "$work/previous"
		mount -o loop,ro "$previous" "$work/mnt" && cp "$work/mnt/live/vmlinuz" "$work/mnt/live/initrd.img" "$work/previous/"
		umount "$work/mnt"
	else
		echo "== vorige testing-ISO nicht ladbar, Update-Teil entfällt"
		previous=""
	fi
fi
key=$(cat /root/.ssh/id_ed25519.pub)
hash=$(printf 'bashclub-test\n' | openssl passwd -6 -stdin)
for spec in ovmf:50 seabios:51; do
	cat >"$work/www/install-${spec%%:*}.yaml" <<Y
version: 1
updates: {auto: true, reboot: window}
hostname: bashclub-iso
ssh_authorized_keys: ["$key"]
users: [{name: admin, password_hash: '$hash'}]
mirror: http://10.91.0.20:3142/deb.debian.org/debian
network: {dhcp: false, mac: '52:54:00:91:00:${spec#*:}', address: 10.91.0.1${spec#*:}/24, gateway: 10.91.0.1, dns: [9.9.9.9]}
pools:
  - {name: rpool, boot: true, layout: mirror, disks: [$(disk 1), $(disk 2)]}
Y
done
# updates ist Pflicht seit #15; die vorige ISO (Teil 6) kennt es seit Lauf 24
cat >"$work/www/install-update.yaml" <<Y
version: 1
hostname: bashclub-update
updates: {auto: true, reboot: window}
ssh_authorized_keys: ["$key"]
users: [{name: admin, password_hash: '$hash'}]
mirror: http://10.91.0.20:3142/deb.debian.org/debian
network: {dhcp: false, mac: '52:54:00:91:00:58', address: 10.91.0.158/24, gateway: 10.91.0.1, dns: [9.9.9.9]}
pools:
  - {name: rpool, boot: true, layout: mirror, disks: [$(disk 1), $(disk 2)]}
Y
# Teil 9: Kernelnamen in der Antwortdatei, wie man sie beim VPS kennt
for spec in ovmf:53 seabios:54; do
	sed -e "s/bashclub-update/bashclub-virtio/" -e "s/:58/:${spec#*:}/" -e "s/10.91.0.158/10.91.0.1${spec#*:}/" \
		-e 's|disks: \[.*\]|disks: [/dev/vda, /dev/vdb]|' "$work/www/install-update.yaml" >"$work/www/install-virtio-${spec%%:*}.yaml"
done
sed -e 's/bashclub-update/bashclub-probe/' -e 's/:58/:59/' -e 's/10.91.0.158/10.91.0.159/' \
	"$work/www/install-update.yaml" >"$work/www/install-probe.yaml"
sed -e 's/bashclub-update/bashclub-probe2/' -e 's/:58/:60/' -e 's/10.91.0.158/10.91.0.160/' \
	"$work/www/install-update.yaml" >"$work/www/install-probe2.yaml"
sed -e 's/bashclub-update/bashclub-sb/' -e 's/:58/:61/' -e 's/10.91.0.158/10.91.0.161/' \
	"$work/www/install-update.yaml" >"$work/www/install-sb.yaml"
: >"$work/httpd.log"
python3 -m http.server -b "$web" -d "$work/www" "$port" >/dev/null 2>"$work/httpd.log" &
httpd=$!
# Ein übrig gebliebener Server auf dem Port (abgebrochener Lauf) lieferte
# zwar aus, aber ohne Protokoll: Teil 8 sähe keinen Abruf
sleep 1
kill -0 "$httpd" 2>/dev/null || { echo "Webserver auf $web:$port startet nicht:" >&2; tail -1 "$work/httpd.log" >&2; exit 1; }
# DHCP im NAT-Netz liefert der Dienst sandbox-dhcp des Proxmox (.220–.249)
trap 'kill $httpd 2>/dev/null; [ -n "$previous" ] && rm -f "$previous"' EXIT

# Teile gleichzeitig starten; je Teil VM, MAC-Endung und Adresse 10.91.0.1<nn>
vms="" pids=""
run() { # $1 vmid, $2 MAC-Endung, $3… Aufruf
	vmid=$1 mac=52:54:00:91:00:$2 installed=10.91.0.1$2
	shift 2
	"$@" >"$work/part-$vmid.log" 2>&1 &
	pids="$pids $!"
	vms="$vms $vmid"
}
started=$(date +%s)
# Teil 9 danach in denselben VMs (VMIDs 9250–9260 sind alle vergeben)
start_virtio() { # $1: ovmf|seabios
	if want start; then part_start "$1"; fi
	if want virtio; then part_virtio "$1"; fi
}
if want start || want virtio; then
	run 9250 53 start_virtio ovmf
	run 9251 54 start_virtio seabios
fi
if want install; then
	run 9252 50 part_install ovmf
	run 9253 51 part_install seabios
fi
want secureboot && run 9254 55 part_secureboot
want network && run 9255 56 part_network
want mokmanager && run 9256 57 part_mokmanager
[ -n "$previous" ] && run 9257 58 part_update
want probe && run 9258 59 part_probe
want probe && run 9259 60 part_hang
want sbprobe && run 9260 61 part_sbprobe
# Nur auf die Teile warten: ein nacktes wait wartete auch auf den Webserver
# shellcheck disable=SC2086
wait $pids

failed=$iso_failed
# Eigene Hostid je Installation (bootpool_checks): UEFI und BIOS verschieden
if [ -s "$work/hostid-ovmf" ] && [ -s "$work/hostid-seabios" ]; then
	if cmp -s "$work/hostid-ovmf" "$work/hostid-seabios"; then
		echo "FEHLER Hostid je Installation verschieden: beide $(cat "$work/hostid-ovmf")"
		failed=1
	else
		echo "OK     Hostid je Installation verschieden ($(cat "$work/hostid-ovmf"), $(cat "$work/hostid-seabios"))"
	fi
fi
for id in $vms; do
	cat "$work/part-$id.log"
	failed=$((failed + $(grep -c '^FEHLER' "$work/part-$id.log")))
	if [ "$keep" != --keep ]; then
		qm stop "$id" >/dev/null 2>&1
		qm destroy "$id" --purge >/dev/null 2>&1
	fi
done
[ "$keep" != --keep ] && echo "== VMs$vms gelöscht"
echo "== Dauer $(($(date +%s) - started)) s"
echo "== Ergebnis: $failed Fehler"
[ "$failed" -eq 0 ]
