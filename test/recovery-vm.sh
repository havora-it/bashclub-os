#!/bin/sh
# shellcheck disable=SC1111 # deutsche Anführungszeichen
# Wiederherstellung von der ISO auf dem Proxmox der Sandbox prüfen (als root
# auf dem Proxmox-Host), je Firmware eine VM, nacheinander:
#   1. unbeaufsichtigt installieren (Mirror), Daten verschlüsselt anlegen
#      (rpool/hv, keyformat=passphrase wie ADR 0025), Snapshot @vorher, danach
#      eine Datei, die das Zurückrollen entfernen muss; ZFSBootMenu von beiden
#      ESPs löschen (und die UEFI-Einträge): Das System startet nicht mehr
#   2. Wiederherstellung starten: UEFI über das echte Bootmenü (GRUB, Taste r),
#      SSH per Befehl über die serielle Konsole; BIOS per Kernel-Zeile mit
#      bashclub.recovery.keys=<URL> (SSH öffnet sich selbst)
#   3. per SSH: Pool nur lesend, dann schreibbar importieren (Hostid des Pools
#      übernommen), mit dem Wiederherstellungsschlüssel (Prüfzeichen)
#      entsperren, BE aus @vorher klonen, ZFSBootMenu neu schreiben, Diagnose,
#      Einmal-Passwort (Nutzer recovery; user/live kommt nicht herein)
#   4. Neustart (UEFI: BootNext) bzw. Ausschalten und Start von der Platte:
#      System läuft aus dem neuen BE, Datei weg, ZBM auf beiden ESPs
#   test/recovery-vm.sh <iso> [--keep]
# Umgebung: VMIDS (Standard "9520 9521"), STORAGE (e2e), ONLY=uefi|bios.
# Sperre, Speichergrenzen: siehe Aufruf in docs/wiederherstellung.md.
set -u
iso=$1
keep=${2:-}
storage=${STORAGE:-e2e}
# shellcheck disable=SC2086 # Liste
set -- ${VMIDS:-9520 9521}
vm_uefi=$1 vm_bios=$2
web=10.91.0.1
port=8520
work=/root/recovery-test
tests=$(cd "$(dirname "$0")" && pwd)
ssh_opts="-o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ConnectTimeout=5"
# für die Passwort-Anmeldung: ohne BatchMode (bei ssh gilt der erste Wert)
pw_opts="-o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ConnectTimeout=5"
vmid='' mac='' installed='' live=''

# shellcheck disable=SC2086,SC2029
on() { timeout 600 ssh $ssh_opts "root@$installed" "cd /; export LANG=C.UTF-8; $*"; }
# shellcheck disable=SC2086,SC2029
rec() { timeout 900 ssh $ssh_opts "root@$live" "cd /; export LANG=de_DE.UTF-8; $*"; }
check() {
	name=$1
	shift
	space || { echo "FEHLER Speicher über 90 %, Abbruch"; cleanup; exit 1; }
	if "$@" >"$work/check-$vmid.out" 2>&1; then
		echo "OK     $name"
	else
		echo "FEHLER $name"
		sed 's/^/       /' "$work/check-$vmid.out" | tail -12
	fi
}
# Grenzen (pvebuild-frei-2026-11-11): Abbruch ab 90 % auf e2e bzw. local-lvm
space() {
	cap=$(zpool list -H -o cap e2e | tr -d %)
	lvm=$(lvs --noheadings -o data_percent pve/data | tr -d ' ' | cut -d. -f1)
	[ "$cap" -lt 90 ] && [ "$lvm" -lt 90 ]
}
reachable() { # $1: Adresse
	for _ in $(seq 90); do
		# shellcheck disable=SC2086
		timeout 20 ssh $ssh_opts "root@$1" true 2>/dev/null && return 0
		sleep 5
	done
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
# Menü in den Markenfarben (Grafit #3b3e44 als Fläche, Orange #f07d1a), wie iso/test-vm.sh
branded() {
	for _ in $(seq 60); do
		sleep 5
		screen "$1"
		sleep 1
		python3 -c "
import sys; d = open('$1', 'rb').read()
sys.exit(0 if d.count(bytes([0x3b, 0x3e, 0x44]) * 50) > 200 and d.count(bytes([0xf0, 0x7d, 0x1a])) > 100 else 1)" 2>/dev/null && return 0
	done
	return 1
}
serial() { python3 "$tests/serial-run.py" "$vmid" "$1" "${2:-300}"; }
disk() { echo "/dev/disk/by-id/scsi-0QEMU_QEMU_HARDDISK_drive-scsi$1"; }
cleanup() {
	[ "$keep" = --keep ] && return
	for id in $vm_uefi $vm_bios; do
		if qm status "$id" >/dev/null 2>&1 && qm config "$id" | grep -q '^name: recovery-test-'; then
			qm stop "$id" >/dev/null 2>&1
			qm destroy "$id" --purge >/dev/null 2>&1
		fi
	done
}
fresh_vm() { # $1: ovmf|seabios
	if qm status "$vmid" >/dev/null 2>&1; then
		qm config "$vmid" | grep -q '^name: recovery-test-' || { echo "FEHLER VM $vmid gehört nicht zu diesem Test"; exit 1; }
		qm stop "$vmid" >/dev/null 2>&1
		qm destroy "$vmid" --purge >/dev/null || exit 1
	fi
	qm create "$vmid" --name "recovery-test-$vmid" --memory 4096 --cores 2 --machine q35 \
		--bios "$1" --scsihw virtio-scsi-single --net0 "virtio=$mac,bridge=vmbr1" --serial0 socket \
		--scsi1 "$storage:10" --scsi2 "$storage:10" --ide2 "local:iso/$(basename "$iso"),media=cdrom" \
		--boot "order=ide2;scsi1;scsi2" >/dev/null || exit 1
	if [ "$1" = ovmf ]; then
		qm set "$vmid" --efidisk0 "$storage:1,efitype=4m,pre-enrolled-keys=0" >/dev/null || exit 1
	fi
}
# Ausdruck nach ADR 0025: 4 Zeilen „gggg gggg gggg gggg  pp“, hier in einer
# Zeile; mit $2 = bad sind die Prüfzeichen der zweiten Zeile falsch
printed() {
	python3 -c "
import hashlib, sys
k, bad = sys.argv[1], sys.argv[2:] == ['bad']
rows = []
for n in range(4):
    line = k[n * 16:(n + 1) * 16]
    check = hashlib.sha256(f'havora-recovery:{n + 1}:{line}'.encode()).hexdigest()[:2]
    if bad and n == 1:
        check = '%02x' % (int(check, 16) ^ 0x5a)
    rows.append(' '.join(line[i:i + 4] for i in range(0, 16, 4)) + ' ' + check)
print('  '.join(rows))" "$@"
}
in_recovery() { serial 'cat /proc/cmdline' | grep -q 'bashclub.mode=recovery'; }
ssh_by_command() { serial "sudo bashclub-recovery ssh on --key-url http://$web:$port/key.pub" 300 | grep -q SHA256; }
# Einmal-Passwort per SSH_ASKPASS (kein sshpass nötig); $1 Nutzer, $2 Datei
password_login() {
	# shellcheck disable=SC2086
	SSH_ASKPASS=$2 SSH_ASKPASS_REQUIRE=force timeout 30 setsid ssh $pw_opts -o PubkeyAuthentication=no \
		-o PreferredAuthentications=password -o NumberOfPasswordPrompts=1 "$1@$live" sudo -n true </dev/null
}
one_time_password() {
	pw=$(rec "bashclub-recovery ssh on --password" | sed -n 's/^recovery: //p')
	[ -n "$pw" ] || return 1
	printf '#!/bin/sh\necho %s\n' "$pw" >"$work/askpass-$vmid"
	printf '#!/bin/sh\necho live\n' >"$work/askpass-live"
	chmod 700 "$work/askpass-$vmid" "$work/askpass-live"
	password_login recovery "$work/askpass-$vmid" && ! password_login user "$work/askpass-live"
}
# SSH schließen: danach kommt niemand mehr herein (laufende Sitzung darf enden)
ssh_closed() {
	rec "bashclub-recovery ssh off" >/dev/null 2>&1
	sleep 2
	# shellcheck disable=SC2086
	! timeout 20 ssh $ssh_opts "root@$live" true 2>/dev/null
}

part() { # $1: ovmf|seabios
	fw=$1
	echo "== Wiederherstellung ($fw, VM $vmid)"
	fresh_vm "$fw"
	cmdline="boot=live components noprompt locales=de_DE.UTF-8 keyboard-layouts=de console=ttyS0,115200 console=tty0 bashclub.config=http://$web:$port/install-$fw.yaml"
	qm set "$vmid" --args "-kernel $work/vmlinuz -initrd $work/initrd.img -append '$cmdline'" >/dev/null
	qm start "$vmid"
	check "Installation endet mit Ausschalten ($fw)" stopped 480
	if [ "$(qm status "$vmid" | cut -d' ' -f2)" != stopped ]; then
		# Weiter geht es nicht sinnvoll: Bildschirm und serielle Ausgabe für die Fehlersuche
		screen "$work/install-haengt-$fw.ppm"
		echo "       Installation nach 40 min nicht fertig, Teil abgebrochen ($work/install-haengt-$fw.ppm)"
		qm stop "$vmid" >/dev/null 2>&1
		return
	fi
	qm set "$vmid" --delete args >/dev/null
	qm set "$vmid" --boot "order=scsi1;scsi2" >/dev/null
	qm start "$vmid"
	check "installiertes System erreichbar ($fw)" reachable "$installed"
	key=$(openssl rand -hex 32)
	# Hostid, die im Pool-Label steht (mit ihr importiert der Kernel des Systems)
	hostid=$(on "zdb -l $(disk 1)-part2 | sed -n 's/^ *hostid: //p' | head -n 1" | xargs printf '%08x')
	echo "       Hostid im Label: $hostid, /etc/hostid des Systems: $(on hostid)"
	# Daten wie Havora (ADR 0025): eigenes Encryption Root, Passphrase = 64 Hex
	check "verschlüsselte Daten, Snapshot @vorher, danach Datei ($fw)" on "printf '%s\n' $key | zfs create -o encryption=on -o keyformat=passphrase -o pbkdf2iters=100000 -o keylocation=prompt -o canmount=noauto -o mountpoint=/srv/hv rpool/hv && zfs mount rpool/hv && echo geheim >/srv/hv/marker && zfs unmount rpool/hv && zfs unload-key rpool/hv && bashclub-be snapshot vorher && touch /etc/nach-snapshot && sync"
	# Start kaputt machen: ZFSBootMenu weg von beiden ESPs, UEFI-Einträge weg
	check "ZFSBootMenu von den ESPs gelöscht ($fw)" on "for d in $(disk 1) $(disk 2); do mount \${d}-part1 /mnt && rm -rf /mnt/EFI/bashclub /mnt/EFI/BOOT /mnt/zfsbootmenu /mnt/syslinux/syslinux.cfg && umount /mnt || exit 1; done; for b in \$(efibootmgr 2>/dev/null | sed -n 's/^Boot\\([0-9A-F]*\\)\\* bashclub [0-9].*/\\1/p'); do efibootmgr -q -b \$b -B; done; ! bashclub-zbm-update --list | grep -q ': aktuell'"
	on "poweroff" >/dev/null 2>&1
	check "ausgeschaltet ($fw)" stopped 60
	qm set "$vmid" --boot "order=ide2;scsi1;scsi2" >/dev/null
	if [ "$fw" = ovmf ]; then
		# Echtes Bootmenü: GRUB, Taste r (Hotkey) startet die Wiederherstellung
		qm start "$vmid"
		for _ in $(seq 14); do sleep 1; qm sendkey "$vmid" r >/dev/null 2>&1; done
		check "Wiederherstellung aus dem GRUB-Menü: Menü in Markenfarben ($work/recovery-$fw.ppm)" branded "$work/recovery-$fw.ppm"
		check "Kernel-Zeile mit bashclub.mode=recovery ($fw)" in_recovery
		check "SSH per Befehl über die serielle Konsole öffnen ($fw)" ssh_by_command
	else
		cmdline="boot=live components noprompt locales=de_DE.UTF-8 keyboard-layouts=de console=ttyS0,115200 console=tty0 bashclub.mode=recovery bashclub.recovery.keys=http://$web:$port/key.pub"
		qm set "$vmid" --args "-kernel $work/vmlinuz -initrd $work/initrd.img -append '$cmdline'" >/dev/null
		qm start "$vmid"
		check "Wiederherstellung per Kernel-Zeile: Menü in Markenfarben ($work/recovery-$fw.ppm)" branded "$work/recovery-$fw.ppm"
	fi
	# -color=never: ip kann im Terminal einfärben (Steuerzeichen um die Adresse)
	live=$(serial "ip -color=never -4 -o addr show scope global" 300 | grep -oE 'inet 10\.[0-9.]+' | cut -d' ' -f2 | head -n 1)
	echo "       Live-System: $live"
	check "SSH in die Wiederherstellung von außen ($fw)" reachable "$live"
	check "Status: kein Pool importiert, Host-Schlüssel nicht die der ISO ($fw)" rec "bashclub-recovery status | grep -q 'Kein Pool importiert' && test \$(ls /etc/ssh/ssh_host_*_key | wc -l) -ge 2 && systemctl is-active -q ssh"
	check "nur lesend importieren, System eingehängt, Datei da, exportieren ($fw)" rec "bashclub-recovery import --readonly rpool && test \$(zpool get -H -o value readonly rpool) = on && test -e /mnt/etc/nach-snapshot && test \$(findmnt -no SOURCE /mnt | tail -n 1) = rpool/ROOT/debian && bashclub-recovery export && ! zpool list rpool 2>/dev/null"
	check "schreibbar importieren, Daten gesperrt ($fw)" rec "bashclub-recovery import rpool >/run/import.out 2>&1; r=\$?; cat /run/import.out; test \$r = 0 && grep -q 'gesperrt: rpool/hv' /run/import.out && zpool get -H -o value readonly rpool | grep -qx off"
	check "Hostid des Pools übernommen ($hostid), ohne -f ($fw)" rec "cat /run/import.out; echo live=\$(hostid); test \$(hostid) = $hostid"
	check "Tippfehler im Ausdruck (Prüfzeichen Zeile 2) abgewiesen ($fw)" rec "printf '%s\n' '$(printed "$key" bad)' | bashclub-recovery unlock --recovery-key rpool/hv 2>&1 | grep -q 'Zeile 2: Prüfzeichen' && test \$(zfs get -H -o value keystatus rpool/hv) = unavailable"
	check "fremder Schlüssel abgewiesen ($fw)" rec "printf '%s\n' '$(printed "$(openssl rand -hex 32)")' | bashclub-recovery unlock --recovery-key rpool/hv 2>&1 | grep -q FEHLER && test \$(zfs get -H -o value keystatus rpool/hv) = unavailable"
	check "mit dem Wiederherstellungsschlüssel (Prüfzeichen) entsperrt, Daten lesbar ($fw)" rec "printf '%s\n' '$(printed "$key")' | bashclub-recovery unlock --recovery-key rpool/hv && zfs mount rpool/hv && test \$(cat /mnt/srv/hv/marker) = geheim && zfs unmount rpool/hv"
	check "BE aus @vorher klonen, bootfs darauf ($fw)" rec "bashclub-recovery be clone rpool/ROOT/debian@vorher --name zurueck && test \$(zpool get -H -o value bootfs rpool) = rpool/ROOT/zurueck && bashclub-recovery be list | grep -q 'rpool/ROOT/zurueck (bootfs)'"
	check "ZFSBootMenu und syslinux neu geschrieben ($fw)" rec "bashclub-recovery boot && mkdir -p /run/esp-test && for d in $(disk 1) $(disk 2); do mount -o ro \${d}-part1 /run/esp-test || exit 1; test -f /run/esp-test/EFI/bashclub/grubx64.efi && test -f /run/esp-test/EFI/BOOT/BOOTX64.EFI && test -f /run/esp-test/syslinux/syslinux.cfg && test -f /run/esp-test/syslinux/ldlinux.sys && test -f /run/esp-test/zfsbootmenu/vmlinuz-bootmenu; r=\$?; umount /run/esp-test; test \$r = 0 || exit 1; done"
	if [ "$fw" = ovmf ]; then
		check "UEFI-Einträge wieder da ($fw)" rec "efibootmgr | grep -q 'bashclub 1' && efibootmgr | grep -q 'bashclub 2'"
	fi
	check "Diagnose: Archiv mit Pool-Status und Journal des Systems ($fw)" rec "a=\$(bashclub-recovery diagnose) && tar -tzf \$a | grep -q zpool-status.txt && tar -tzf \$a | grep -q journal-system && ! tar -xzOf \$a | grep -q $key"
	check "Einmal-Passwort: recovery mit sudo, user/live abgewiesen ($fw)" one_time_password
	check "SSH schließen: niemand kommt mehr herein ($fw)" ssh_closed
	# SSH ist zu: Neustart über die serielle Konsole
	if [ "$fw" = ovmf ]; then
		serial "sudo bashclub-recovery reboot" 30 2>&1 | tail -n 5 | sed 's/^/       reboot: /' 
		sleep 20
	else
		serial "sudo bashclub-recovery poweroff" 30 2>&1 | tail -n 5 | sed 's/^/       poweroff: /' 
		check "ausgeschaltet nach Export ($fw)" stopped 60
		qm stop "$vmid" >/dev/null 2>&1
		qm set "$vmid" --delete args >/dev/null
		qm set "$vmid" --boot "order=scsi1;scsi2" >/dev/null
		qm start "$vmid"
	fi
	check "Neustart ins System erreichbar ($fw)" reachable "$installed"
	check "System läuft aus dem neuen BE, Datei nach dem Snapshot weg, Pool gesund ($fw)" on "test \$(findmnt -no SOURCE /) = rpool/ROOT/zurueck && test ! -e /etc/nach-snapshot && zpool status -x rpool | grep -q healthy"
	check "ZFSBootMenu auf beiden ESPs aktuell ($fw)" on "test \$(bashclub-zbm-update --list | grep -c ': aktuell') = 2"
	if [ "$fw" = ovmf ]; then
		check "Start über den Eintrag bashclub 1 ($fw)" on "efibootmgr | grep -q \"BootCurrent: \$(efibootmgr | sed -n 's/^Boot\\([0-9A-F]*\\)\\* bashclub 1\\b.*/\\1/p' | head -n 1)\""
	fi
	check "Daten mit dem Schlüssel weiter lesbar ($fw)" on "printf '%s\n' $key | zfs load-key rpool/hv && zfs mount rpool/hv && test \$(cat /srv/hv/marker) = geheim"
}

mkdir -p "$work/www" "$work/mnt"
space || { echo "FEHLER Speicher über 90 %"; exit 1; }
cp "$iso" /var/lib/vz/template/iso/ || exit 1
mount -o loop,ro "$iso" "$work/mnt" && cp "$work/mnt/live/vmlinuz" "$work/mnt/live/initrd.img" "$work/"
umount "$work/mnt"
pub=$(cat /root/.ssh/id_ed25519.pub)
cp /root/.ssh/id_ed25519.pub "$work/www/key.pub"
hash=$(printf 'bashclub-test\n' | openssl passwd -6 -stdin)
for spec in ovmf:52:$vm_uefi seabios:53:$vm_bios; do
	fw=${spec%%:*} rest=${spec#*:}
	cat >"$work/www/install-$fw.yaml" <<Y
version: 1
updates: {auto: true, reboot: never}
hostname: recovery-$fw
ssh_authorized_keys: ["$pub"]
users: [{name: admin, password_hash: '$hash'}]
mirror: http://10.91.0.20:3142/deb.debian.org/debian
network: {dhcp: false, mac: '52:54:00:91:05:${rest%%:*}', address: 10.91.0.${rest%%:*}/24, gateway: 10.91.0.1, dns: [9.9.9.9]}
pools:
  - {name: rpool, boot: true, layout: mirror, disks: [$(disk 1), $(disk 2)]}
Y
done
python3 -m http.server -b "$web" -d "$work/www" "$port" >/dev/null 2>"$work/httpd.log" &
httpd=$!
trap 'kill $httpd 2>/dev/null; cleanup; rm -f "/var/lib/vz/template/iso/$(basename "$iso")"' EXIT
started=$(date +%s)
if [ "${ONLY:-uefi}" != bios ]; then
	vmid=$vm_uefi mac=52:54:00:91:05:52 installed=10.91.0.52
	part ovmf >"$work/part-$vmid.log" 2>&1
	cat "$work/part-$vmid.log"
	cleanup
fi
if [ "${ONLY:-bios}" != uefi ]; then
	vmid=$vm_bios mac=52:54:00:91:05:53 installed=10.91.0.53
	part seabios >"$work/part-$vmid.log" 2>&1
	cat "$work/part-$vmid.log"
fi
failed=$(cat "$work"/part-*.log | grep -c '^FEHLER')
echo "== Dauer $(($(date +%s) - started)) s"
echo "== Ergebnis: $failed Fehler"
[ "$failed" -eq 0 ]
