#!/bin/sh
# Vorlage für Secure-Boot-Tests (Proxmox der Sandbox): Klon der Basisvorlage
# mit OVMF, Microsoft-Schlüsseln und eingeschriebenem bashclub-Testschlüssel
# (MOK im EFI-Speicher), ohne Debians zfs-dkms. Spart je Testlauf das
# Einschreiben per MokManager.
#   test/secureboot-template.sh <mok.der> [basis-vorlage] [vmid]
set -eu
mok=$1
base=${2:-9201}
vmid=${3:-9202}
here=$(cd "$(dirname "$0")" && pwd)
ip=10.91.0.200
ssh_opts="-o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ConnectTimeout=5"
# shellcheck disable=SC2086,SC2029
vm() { ssh $ssh_opts "root@$ip" "$@"; }
wait_vm() { sleep 15; until vm true 2>/dev/null; do sleep 3; done; }

qm status "$vmid" >/dev/null 2>&1 && { echo "VM $vmid existiert bereits" >&2; exit 1; }
qm clone "$base" "$vmid" --name "bashclub-sb-base-$vmid" --full 1 >/dev/null
qm set "$vmid" --bios ovmf --machine q35 --efidisk0 local-lvm:1,efitype=4m,pre-enrolled-keys=1 \
	--ipconfig0 "ip=$ip/24,gw=10.91.0.1" >/dev/null
qm start "$vmid"
wait_vm
# shellcheck disable=SC2086
scp $ssh_opts -q "$mok" "root@$ip:/root/mok.der"
vm "cloud-init status --wait >/dev/null 2>&1 || true
	DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=300 purge -qq -y zfs-dkms >/dev/null
	DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=300 install -qq -y mokutil python3-yaml python3-jsonschema debootstrap gdisk dosfstools >/dev/null
	printf 'bashclub\nbashclub\n' | mokutil --import /root/mok.der"
python3 "$here/mokenroll.py" "$vmid" bashclub /tmp/sb-template-serial.log &
enroll=$!
sleep 1
vm "systemctl reboot" 2>/dev/null || true
wait "$enroll"
wait_vm
vm "mokutil --sb-state; mokutil --list-enrolled | grep -q 'bashclub TEST' && echo 'Schlüssel eingeschrieben'
	cloud-init clean --logs --machine-id; poweroff" || true
while [ "$(qm status "$vmid" | cut -d' ' -f2)" != stopped ]; do sleep 2; done
qm template "$vmid"
echo "Vorlage $vmid fertig"
