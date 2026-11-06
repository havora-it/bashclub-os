#!/bin/sh
# Installation auf einer frischen VM (Proxmox der Sandbox), als root auf dem
# Proxmox-Host. Live-System: Vorlage 9200 (Debian 13 mit ZFS), UEFI ohne
# Secure Boot. Boot-Pool Mirror auf zwei Platten, Datenpool RAIDZ1 auf drei.
#   test/install-vm.sh <installer.tar> <debs> <zbm> [--keep]
set -u
tarball=$1
debs=$2
zbm=$3
keep=${4:-}
vmid=9241
live=10.91.0.141
installed=10.91.0.142
failed=0
ssh_opts="-o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ConnectTimeout=5"
# shellcheck disable=SC2086,SC2029
on() { host=$1; shift; timeout 1800 ssh $ssh_opts "root@$host" "cd /; $*"; }
check() {
	name=$1
	shift
	if "$@" >/tmp/bdi-check.out 2>&1; then
		echo "OK     $name"
	else
		echo "FEHLER $name"
		sed 's/^/       /' /tmp/bdi-check.out | tail -8
		failed=$((failed + 1))
	fi
}
wait_for() {
	sleep 20
	for _ in $(seq 60); do on "$1" true 2>/dev/null && return 0; sleep 5; done
	return 1
}
stop_vm() {
	qm shutdown "$vmid" --timeout 60 >/dev/null 2>&1 || qm stop "$vmid" >/dev/null 2>&1
	while [ "$(qm status "$vmid" | cut -d' ' -f2)" != stopped ]; do sleep 2; done
}
disk() { echo "/dev/disk/by-id/scsi-0QEMU_QEMU_HARDDISK_drive-scsi$1"; }

if qm status "$vmid" >/dev/null 2>&1; then
	qm stop "$vmid" >/dev/null 2>&1
	qm destroy "$vmid" --purge >/dev/null || exit 1
fi
qm clone "${TEMPLATE:-9201}" "$vmid" --name bashclub-install-test >/dev/null || exit 1
qm set "$vmid" --bios ovmf --machine q35 --efidisk0 local-lvm:1,efitype=4m,pre-enrolled-keys=0 \
	--ipconfig0 "ip=$live/24,gw=10.91.0.1" --memory 4096 --cores 2 \
	--scsi1 local-lvm:10 --scsi2 local-lvm:10 --scsi3 local-lvm:5 --scsi4 local-lvm:5 --scsi5 local-lvm:5 >/dev/null || exit 1
qm start "$vmid" || exit 1
wait_for "$live" || { echo "Live-System nicht erreichbar"; exit 1; }

on "$live" "mkdir -p /root/bdi /root/debs /root/zbm"
# shellcheck disable=SC2086
scp $ssh_opts -q "$tarball" "root@$live:/root/bdi.tar"
# shellcheck disable=SC2086
scp $ssh_opts -q "$debs"/*.deb "root@$live:/root/debs/"
# shellcheck disable=SC2086
scp $ssh_opts -q "$zbm"/zfsbootmenu.EFI "$zbm"/vmlinuz-bootmenu "$zbm"/initramfs-bootmenu.img "root@$live:/root/zbm/"
key=$(cat /root/.ssh/id_ed25519.pub)
on "$live" "cat > /root/install.yaml" <<Y
version: 1
updates: {auto: true, reboot: window}
hostname: bashclub-test.example.org
ssh_authorized_keys: ["$key"]
mirror: ${MIRROR:-http://10.91.0.20:3142/deb.debian.org/debian}
network: {dhcp: false, address: $installed/24, gateway: 10.91.0.1, dns: [9.9.9.9]}
pools:
  - {name: rpool, boot: true, layout: mirror, disks: [$(disk 1), $(disk 2)]}
  - {name: tank, layout: raidz1, disks: [$(disk 3), $(disk 4), $(disk 5)]}
Y
check "Live-System vorbereiten" on "$live" "cloud-init status --wait >/dev/null 2>&1; tar -C /root/bdi -xf /root/bdi.tar && \
	DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=300 install -qq -y python3-yaml python3-jsonschema debootstrap gdisk dosfstools >/dev/null"
check "validate" on "$live" "cd /root/bdi && python3 -m bashclub_install validate /root/install.yaml"
check "Installation" on "$live" "cd /root/bdi && python3 -m bashclub_install install /root/install.yaml --packages /root/debs --zbm /root/zbm --log /root/install.log"
[ "$failed" -eq 0 ] || { on "$live" "tail -30 /root/install.log"; exit 1; }

echo "== UEFI: Start vom Mirror"
stop_vm
qm set "$vmid" --boot "order=scsi1;scsi2" >/dev/null
qm start "$vmid"
check "installiertes System erreichbar" wait_for "$installed"
check "Root auf rpool/ROOT/debian" on "$installed" "test \$(findmnt -no SOURCE /) = rpool/ROOT/debian"
check "Kernel und ZFS 2.4.4" on "$installed" "uname -r | grep -q deb13 && zfs version | head -1 | grep -q zfs-2.4.4 && cat /sys/module/zfs/version | grep -q ^2.4.4"
check "rpool Mirror ONLINE" on "$installed" "test \$(zpool list -H -o health rpool) = ONLINE && zpool status rpool | grep -q mirror-0"
check "tank RAIDZ1 beim Start importiert und eingehängt" on "$installed" "test \$(zpool list -H -o health tank) = ONLINE && zpool status tank | grep -q raidz1-0 && findmnt -no SOURCE /tank | grep -qx tank"
check "Rechnername mit Domain" on "$installed" "test \$(hostname) = bashclub-test && test \$(hostname -f) = bashclub-test.example.org"
check "SSH nur mit Schlüssel" on "$installed" "sshd -T | grep -qx 'passwordauthentication no'"
check "Booteinträge je Platte" on "$installed" "test \$(efibootmgr | grep -c 'bashclub [12]') = 2"

echo "== Ausfall der ersten Boot-Platte"
stop_vm
qm set "$vmid" --delete scsi1 >/dev/null
qm set "$vmid" --boot "order=scsi2" >/dev/null
qm start "$vmid"
check "Start von der zweiten Platte" wait_for "$installed"
check "rpool DEGRADED, läuft" on "$installed" "zpool status rpool | grep -q DEGRADED && test \$(findmnt -no SOURCE /) = rpool/ROOT/debian"

echo "== BIOS (syslinux auf der ESP)"
stop_vm
qm set "$vmid" --bios seabios >/dev/null
qm start "$vmid"
check "Start über BIOS" wait_for "$installed"
check "kein EFI, Root auf ZFS" on "$installed" "test ! -d /sys/firmware/efi && test \$(findmnt -no SOURCE /) = rpool/ROOT/debian"

if [ "$keep" != --keep ]; then
	qm stop "$vmid" >/dev/null 2>&1; qm destroy "$vmid" --purge >/dev/null
	echo "== VM $vmid gelöscht"
fi
echo "== Ergebnis: $failed Fehler"
[ "$failed" -eq 0 ]
