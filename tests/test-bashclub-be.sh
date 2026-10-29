#!/bin/sh
# bashclub-be prepare --shutdown: erkennt das Herunterfahren auch, wenn
# systemd sich gerade neu ausführt (daemon-reexec, systemctl meldet kurz
# „unknown“). Ohne ZFS und systemd: systemctl, findmnt, zpool, logger und
# sleep sind Attrappen; der Zustand no-probe beendet prepare gleich nach
# der Erkennung mit einer Meldung in last-prepare.
# Bleibt systemd unerreichbar, wird trotzdem vorbereitet (mit Warnung); läuft
# unattended-upgrades bzw. dpkg beim Vorbereiten noch (Zeitlimit überschritten),
# steht eine Warnung in last-prepare. Die Unit wartet auf unattended-upgrades.
# bashclub-be reboot: geht der Auftrag verloren (logind ruft systemd
# während eines daemon-reexec), wird er wiederholt.
set -u
cd "$(dirname "$0")/.." || exit 1
w=$(mktemp -d)
trap 'rm -rf "$w"' EXIT
mkdir -p "$w/stub" "$w/st"
# systemctl is-system-running: je Aufruf die nächste Zeile aus answers,
# danach die letzte; leere Zeile = nicht erreichbar (wie während daemon-reexec)
cat >"$w/stub/systemctl" <<S
#!/bin/sh
# reboot: Aufträge zählen; ab dem in stop-after genannten fährt das System herunter
case "\$*" in *reboot*) echo \$((\$(cat "$w/reboots" 2>/dev/null || echo 0) + 1)) >"$w/reboots"; exit 0 ;; esac
if [ -s "$w/stop-after" ] && [ "\$(cat "$w/reboots" 2>/dev/null || echo 0)" -ge "\$(cat "$w/stop-after")" ]; then echo stopping; exit 0; fi
n=\$((\$(cat "$w/calls" 2>/dev/null || echo 0) + 1))
echo "\$n" >"$w/calls"
a=\$(sed -n "\${n}p" "$w/answers")
[ -n "\$a" ] || a=\$(tail -n 1 "$w/answers")
if [ "\$a" = - ]; then echo "Failed to connect to system scope bus" >&2; echo unknown; exit 1; fi
echo "\$a"
S
cat >"$w/stub/findmnt" <<'S'
#!/bin/sh
case "$*" in *FSTYPE*) echo zfs ;; *) echo rpool/ROOT/debian ;; esac
S
printf '#!/bin/sh\nprintf "rpool\\trpool/ROOT/debian\\n"\n' >"$w/stub/zpool"
printf '#!/bin/sh\nexit 0\n' >"$w/stub/logger"
printf '#!/bin/sh\nexit 0\n' >"$w/stub/sleep"
# pgrep: unattended-upgrades bzw. dpkg läuft, solange es die Datei uu gibt
printf '#!/bin/sh\n[ -e "%s/uu" ]\n' "$w" >"$w/stub/pgrep"
# Reboot-Guard: ein Kernel mit ZFS-Modul im initramfs
mkdir -p "$w/boot"
: >"$w/boot/vmlinuz-6.12.0-t"
: >"$w/boot/initrd.img-6.12.0-t"
printf '#!/bin/sh\necho 6.12.0-t\n' >"$w/stub/linux-version"
printf '#!/bin/sh\necho /lib/modules/6.12.0-t/updates/zfs.ko\n' >"$w/stub/modinfo"
printf '#!/bin/sh\necho usr/lib/modules/6.12.0-t/updates/zfs.ko\n' >"$w/stub/lsinitramfs"
chmod +x "$w"/stub/*
PATH=$w/stub:$PATH
: >"$w/st/no-probe"
export BASHCLUB_BE_CONF="$w/none.conf" BASHCLUB_BE_STATE="$w/st" BASHCLUB_BE_LIB="$w/lib" BASHCLUB_BE_SHUTDOWN_WAIT=3 \
	BASHCLUB_BE_BOOT="$w/boot" BASHCLUB_BE_REBOOT_WAIT=4

failed=0
ok() { echo "OK     $1"; }
bad() { echo "FEHLER $1"; failed=$((failed + 1)); }
# <beschreibung> <antworten von systemctl, Leerzeichen getrennt> <muster in last-prepare oder -> [<weiteres muster>]
run() {
	rm -rf "${w:?}/lib" "${w:?}/calls"
	# shellcheck disable=SC2086 # Liste der Antworten
	printf '%s\n' $2 >"$w/answers"
	out=$(sh packages/bashclub-boot-env/bashclub-be prepare --shutdown 2>&1)
	rc=$?
	got=$(cat "$w/lib/last-prepare" 2>/dev/null)
	if [ "$3" = - ]; then
		if [ $rc = 0 ] && [ -z "$got" ]; then ok "$1"; else bad "$1 (rc $rc, last-prepare: $got, $out)"; fi
	elif [ $rc = 0 ] && printf '%s' "$got" | grep -q -- "$3" && printf '%s' "$got" | grep -q -- "${4:-.}"; then
		ok "$1"
	else
		bad "$1 (rc $rc, last-prepare: ${got:-fehlt}, $out)"
	fi
}

run "kein Herunterfahren (Paket-Update, von Hand): nichts vorbereitet" running -
run "Start noch nicht fertig: nichts vorbereitet" starting -
run "Herunterfahren erkannt" stopping "ohne Probe (bashclub-be reboot --no-probe)"
run "daemon-reexec beim Herunterfahren: erneut gefragt, Herunterfahren erkannt" "- - stopping" "ohne Probe (bashclub-be reboot --no-probe)"
run "daemon-reexec ohne Herunterfahren: erneut gefragt, nichts vorbereitet" "- running" -
run "systemd bleibt unerreichbar: trotzdem vorbereitet, mit Warnung" "-" "ohne Probe (bashclub-be reboot --no-probe)" "Warnung: Zustand von systemd nach 3 s unbekannt (unknown)"
if [ "$(cat "$w/calls")" = 3 ]; then ok "höchstens SHUTDOWN_WAIT Versuche"; else bad "Versuche: $(cat "$w/calls") statt 3"; fi
run "Herunterfahren ohne laufendes unattended-upgrades: keine Warnung" stopping "ohne Probe (bashclub-be reboot --no-probe)"
if grep -q Warnung "$w/lib/last-prepare"; then bad "unerwartete Warnung: $(cat "$w/lib/last-prepare")"; else ok "last-prepare ohne Warnung"; fi
: >"$w/uu"
run "unattended-upgrades läuft noch (Zeitlimit): vorbereitet, mit Warnung" stopping "ohne Probe (bashclub-be reboot --no-probe)" "Warnung: unattended-upgrades bzw. dpkg läuft beim Herunterfahren noch"
run "unattended-upgrades läuft, kein Herunterfahren: nichts vorbereitet" running -
rm -f "$w/uu"

# Unit: beim Herunterfahren erst nach unattended-upgrades.service gestoppt
# (Before=, umgekehrte Reihenfolge), mit Zeitlimit für dessen Stop
u=packages/bashclub-boot-env
if grep -qx 'Before=unattended-upgrades.service' "$u/bashclub-be-prepare.service" &&
	grep -qx 'TimeoutStopSec=10min' "$u/unattended-upgrades.conf" &&
	grep -q 'unattended-upgrades.conf .*/unattended-upgrades.service.d/bashclub-be.conf' packages/build.sh &&
	grep -q 'control bashclub-updates all "Depends: .*unattended-upgrades, python3-gi' packages/build.sh; then
	ok "prepare wartet auf unattended-upgrades (Before=, Zeitlimit 10 min, python3-gi)"
else
	bad "prepare-Unit ohne Ordnung nach unattended-upgrades bzw. ohne Zeitlimit"
fi

# <beschreibung> <Auftrag, ab dem das Herunterfahren beginnt> <Rückgabe> <Aufträge>
reboot_run() {
	rm -f "$w/reboots" "$w/calls"
	echo "$2" >"$w/stop-after"
	echo running >"$w/answers"
	out=$(sh packages/bashclub-boot-env/bashclub-be reboot 2>&1)
	rc=$?
	got=$(cat "$w/reboots" 2>/dev/null || echo 0)
	if [ "$rc" = "$3" ] && [ "$got" = "$4" ]; then ok "$1"; else bad "$1 (rc $rc, Aufträge $got, $out)"; fi
}
rm -f "$w/st/no-probe"
reboot_run "Neustart beginnt: ein Auftrag" 1 0 1
reboot_run "Auftrag verloren (daemon-reexec): erneut angefordert, Neustart beginnt" 2 0 2
reboot_run "Herunterfahren beginnt nie: drei Aufträge, dann Fehler" 99 1 3
rm -f "$w/stop-after"

[ "$failed" = 0 ] || { echo "$failed Fehler"; exit 1; }
