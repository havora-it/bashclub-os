#!/bin/sh
# Installation unter Secure Boot (Proxmox der Sandbox), als root auf dem
# Proxmox-Host. Kette: Firmware (Microsoft-CA) → shim (Debian) → ZBM (MOK) →
# kexec Debian-Kernel → OpenZFS-Modul (MOK). Der Testschlüssel wird per
# MokManager eingeschrieben (test/mokenroll.py über die serielle Konsole).
#   test/secureboot-vm.sh <installer.tar> <debs> <zbm> <mok.der> [--keep]
set -u
tarball=$1
debs=$2
zbm=$3
mok=$4
keep=${5:-}
here=$(cd "$(dirname "$0")" && pwd)
vmid=9242
live=10.91.0.141
installed=10.91.0.142
failed=0
ssh_opts="-o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ConnectTimeout=5"
# shellcheck disable=SC2086,SC2029
on() { host=$1; shift; timeout 1800 ssh $ssh_opts "root@$host" "cd /; $*"; }
check() {
	name=$1
	shift
	if "$@" >/tmp/bdi-sb.out 2>&1; then
		echo "OK     $name"
	else
		echo "FEHLER $name"
		sed 's/^/       /' /tmp/bdi-sb.out | tail -8
		failed=$((failed + 1))
	fi
}
wait_for() {
	sleep 20
	for _ in $(seq 60); do on "$1" true 2>/dev/null && return 0; sleep 5; done
	return 1
}
disk() { echo "/dev/disk/by-id/scsi-0QEMU_QEMU_HARDDISK_drive-scsi$1"; }

if qm status "$vmid" >/dev/null 2>&1; then
	qm stop "$vmid" >/dev/null 2>&1
	qm destroy "$vmid" --purge >/dev/null || exit 1
fi
qm clone "${TEMPLATE:-9202}" "$vmid" --name bashclub-sb-test >/dev/null || exit 1
# pre-enrolled-keys=1: Microsoft-Schlüssel, Secure Boot an (Vorlage 9202 bringt
# ihren EFI-Speicher mit, dann bleibt er)
if ! qm config "$vmid" | grep -q '^efidisk0'; then
	qm set "$vmid" --bios ovmf --machine q35 --efidisk0 local-lvm:1,efitype=4m,pre-enrolled-keys=1 >/dev/null || exit 1
fi
qm set "$vmid" \
	--ipconfig0 "ip=$live/24,gw=10.91.0.1" --memory 4096 --cores 2 \
	--scsi1 local-lvm:10 --scsi2 local-lvm:10 >/dev/null || exit 1
qm start "$vmid" || exit 1
wait_for "$live" || { echo "Live-System nicht erreichbar"; exit 1; }
check "Live-System unter Secure Boot" on "$live" "mokutil --sb-state | grep -q 'SecureBoot enabled'"

echo "== Testschlüssel per MokManager einschreiben"
# Vorlage 9202 (secureboot-template.sh) hat ihn schon im EFI-Speicher
if on "$live" "mokutil --list-enrolled 2>/dev/null | grep -q 'bashclub TEST'"; then
	echo "OK     Schlüssel schon eingeschrieben (Vorlage)"
else
	# shellcheck disable=SC2086
	scp $ssh_opts -q "$mok" "root@$live:/root/mok.der"
	on "$live" "cloud-init status --wait >/dev/null 2>&1; DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=300 install -qq -y mokutil >/dev/null; printf 'bashclub\nbashclub\n' | mokutil --import /root/mok.der" >/dev/null 2>&1
	python3 "$here/mokenroll.py" "$vmid" bashclub /tmp/bdi-mok-serial.log >/tmp/bdi-mok.out 2>&1 &
	enroll=$!
	sleep 1
	on "$live" "systemctl reboot" 2>/dev/null
	check "MokManager bedient" wait "$enroll"
	check "Live-System wieder da" wait_for "$live"
	check "Schlüssel eingeschrieben" on "$live" "mokutil --list-enrolled | grep -q 'bashclub TEST'"
fi

echo "== Live-System mit signierten Modulen, Installation"
on "$live" "mkdir -p /root/bdi /root/debs /root/zbm"
# shellcheck disable=SC2086
scp $ssh_opts -q "$tarball" "root@$live:/root/bdi.tar"
# shellcheck disable=SC2086
scp $ssh_opts -q "$debs"/*.deb "root@$live:/root/debs/"
# shellcheck disable=SC2086
scp $ssh_opts -q "$zbm"/zfsbootmenu.EFI "$zbm"/vmlinuz-bootmenu "$zbm"/initramfs-bootmenu.img "root@$live:/root/zbm/"
# zfs-dkms der Vorlage zuerst entfernen: dessen Modul in updates/dkms hat
# Vorrang vor extra/ (im Produkt verhindert das bashclub-zfs-kernel)
check "unsere OpenZFS-Pakete im Live-System, Modul lädt unter SB" on "$live" "tar -C /root/bdi -xf /root/bdi.tar && cd /root/debs && \
	DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=300 purge -qq -y zfs-dkms >/dev/null && \
	DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=300 install -qq -y ./openzfs-zfs-modules-*.deb ./openzfs-zfsutils_*.deb \
	./openzfs-libnvpair3_*.deb ./openzfs-libuutil3_*.deb ./openzfs-libzfs7_*.deb ./openzfs-libzfsbootenv1_*.deb ./openzfs-libzpool7_*.deb \
	python3-yaml python3-jsonschema debootstrap gdisk dosfstools >/dev/null && modprobe zfs && modinfo -F signer zfs | grep -q 'bashclub TEST'"
key=$(cat /root/.ssh/id_ed25519.pub)
on "$live" "cat > /root/install.yaml" <<Y
version: 1
updates: {auto: true, reboot: window}
hostname: bashclub-sb
ssh_authorized_keys: ["$key"]
mirror: ${MIRROR:-http://10.91.0.20:3142/deb.debian.org/debian}
network: {dhcp: false, address: $installed/24, gateway: 10.91.0.1, dns: [9.9.9.9]}
pools:
  - {name: rpool, boot: true, layout: mirror, disks: [$(disk 1), $(disk 2)]}
Y
check "Installation" on "$live" "cd /root/bdi && python3 -m bashclub_install install /root/install.yaml --packages /root/debs --zbm /root/zbm --log /root/install.log"
[ "$failed" -eq 0 ] || exit 1

echo "== Start unter Secure Boot"
qm shutdown "$vmid" --timeout 60 >/dev/null 2>&1 || qm stop "$vmid" >/dev/null
qm set "$vmid" --boot "order=scsi1;scsi2" >/dev/null
qm start "$vmid"
check "installiertes System erreichbar" wait_for "$installed"
check "Secure Boot an, Lockdown" on "$installed" "mokutil --sb-state | grep -q 'SecureBoot enabled' && grep -q '\\[integrity\\]\\|\\[confidentiality\\]' /sys/kernel/security/lockdown"
check "ZFS-Modul mit bashclub-Schlüssel, Root auf ZFS" on "$installed" "modinfo -F signer zfs | grep -q 'bashclub TEST' && test \$(findmnt -no SOURCE /) = rpool/ROOT/debian"

echo "== Rückfall ohne NVRAM-Einträge (EFI/BOOT/BOOTX64.EFI)"
check "bashclub-Einträge gelöscht" on "$installed" "for n in \$(efibootmgr | sed -n 's/^Boot\\([0-9A-F]*\\)\\* bashclub.*/\\1/p'); do efibootmgr -q -b \$n -B; done; ! efibootmgr | grep -q bashclub"
on "$installed" "systemctl reboot" 2>/dev/null
check "Start über den Rückfallpfad" wait_for "$installed"
check "weiter unter Secure Boot" on "$installed" "mokutil --sb-state | grep -q 'SecureBoot enabled' && test \$(findmnt -no SOURCE /) = rpool/ROOT/debian"

if [ "$keep" != --keep ]; then
	qm stop "$vmid" >/dev/null 2>&1; qm destroy "$vmid" --purge >/dev/null
	echo "== VM $vmid gelöscht"
fi
echo "== Ergebnis: $failed Fehler"
[ "$failed" -eq 0 ]
