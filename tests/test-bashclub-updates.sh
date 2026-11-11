#!/bin/sh
# Neustart-Logik von bashclub-updates (ADR 0021 Schritt 1): Fenster, busy.d,
# notify.d, Verschieben, Frist, now. Ohne systemd und ohne echten Neustart:
# needrestart, bashclub-be, systemctl und logger sind Attrappen.
set -u
cd "$(dirname "$0")/.." || exit 1
w=$(mktemp -d)
trap 'rm -rf "$w"' EXIT
mkdir -p "$w/stub" "$w/usr/busy.d" "$w/usr/notify.d" "$w/etc/busy.d"
cat >"$w/stub/needrestart" <<S
#!/bin/sh
[ -e "$w/need" ] && printf 'NEEDRESTART-KSTA: 3\nNEEDRESTART-KCUR: 6.12.107\nNEEDRESTART-KEXP: 6.12.113\n'
exit 0
S
printf '#!/bin/sh\necho "BASHCLUB-BE $*"\n' >"$w/stub/bashclub-be"
printf '#!/bin/sh\nexit 3\n' >"$w/stub/systemctl"
printf '#!/bin/sh\nexit 0\n' >"$w/stub/logger"
# shellcheck disable=SC2016 # erst das Hook-Skript wertet aus
printf '#!/bin/sh\necho "$1|$BASHCLUB_UPDATES_REASONS" >>"%s/notes"\n' "$w" >"$w/usr/notify.d/10-log"
printf '#!/bin/sh\necho "1 Call läuft"\nexit 1\n' >"$w/call"
chmod +x "$w"/stub/* "$w/usr/notify.d/10-log" "$w/call"
PATH=$w/stub:$PATH
export BASHCLUB_UPDATES_ROOTFS=zfs BASHCLUB_UPDATES_CONF="$w/u.conf" BASHCLUB_UPDATES_STATE="$w/st" BASHCLUB_UPDATES_LIB="$w/lib" \
	BASHCLUB_UPDATES_HOOKS="$w/usr $w/etc" BASHCLUB_UPDATES_REQUIRED="$w/rr"
u() { sh packages/bashclub-updates/bashclub-updates "$@" 2>&1; }

failed=0
ok() { echo "OK     $1"; }
bad() { echo "FEHLER $1"; failed=$((failed + 1)); }
# <beschreibung> <muster> <ausgabe>: Ausgabe enthält das Muster (bzw. nicht: !muster)
has() {
	case $2 in
	!*) if printf '%s' "$3" | grep -q -- "${2#!}"; then bad "$1"; else ok "$1"; fi ;;
	*) if printf '%s' "$3" | grep -q -- "$2"; then ok "$1"; else bad "$1"; fi ;;
	esac
}
window() { # <minuten relativ zu jetzt>: Fensterbeginn
	printf 'REBOOT=window\nREBOOT_CALENDAR="*-*-* %s:00"\n' "$(date -d "$1 min" +%H:%M)" >"$w/u.conf"
}
notes() { cat "$w/notes" 2>/dev/null; }

window -5
has "ohne Grund kein Neustart" "!BASHCLUB-BE" "$(u reboot-check)"
touch "$w/need"
window 180
has "außerhalb des Fensters kein Neustart" "!BASHCLUB-BE" "$(u reboot-check)"
has "Ankündigung planned" "^planned|Kernel 6.12.107 → 6.12.113" "$(notes)"
u reboot-check >/dev/null
has "planned nur einmal" "!planned.*planned" "$(notes | tr '\n' ' ')"
window -5
cp "$w/call" "$w/usr/busy.d/20-call"
has "busy.d hält den Neustart auf" "später: 20-call: 1 Call läuft" "$(u reboot-check)"
ln -s /dev/null "$w/etc/busy.d/20-call"
has "Link auf /dev/null schaltet busy.d ab, Neustart im Fenster" "BASHCLUB-BE reboot" "$(u reboot-check)"
has "Ankündigung reboot" "^reboot|" "$(notes)"
rm "$w/etc/busy.d/20-call" "$w/usr/busy.d/20-call"
u postpone 2h >/dev/null
has "Ankündigung postponed" "^postponed|" "$(notes)"
has "Verschiebung wirkt" "verschoben bis" "$(u reboot-check)"
has "Verschieben höchstens bis zur Frist" "nur bis zur Frist" "$(u postpone 30d)"
s=$(u status)
has "Status zeigt Frist" "^Frist: " "$s"
has "Status zeigt Verschiebung" "^Verschoben bis: " "$s"
has "Status zeigt busy.d" "^Aktiv (busy.d): nichts" "$s"
echo $(($(date +%s) - 6 * 86400 - 3600)) >"$w/lib/needed-since"
u reboot-check >/dev/null
has "Vorwarnung deadline-soon 24 h vor der Frist" "^deadline-soon|" "$(notes)"
u reboot-check >/dev/null
has "deadline-soon nur einmal" "!deadline-soon.*deadline-soon" "$(notes | tr '\n' ' ')"
echo $(($(date +%s) - 8 * 86400)) >"$w/lib/needed-since"
cp "$w/call" "$w/usr/busy.d/20-call"
has "nach der Frist Neustart trotz busy.d und Verschiebung" "BASHCLUB-BE reboot" "$(u reboot-check)"
has "Ankündigung deadline" "^deadline|" "$(notes)"
window 180
has "auch nach der Frist nur im Fenster" "!BASHCLUB-BE" "$(u reboot-check)"
has "now startet sofort neu" "BASHCLUB-BE reboot" "$(u now)"
# Ohne Boot Environments (Root ext4 bzw. bashclub-be fehlt): systemctl reboot
mkdir -p "$w/stub2"
# shellcheck disable=SC2016 # erst die Attrappe wertet aus
printf '#!/bin/sh\n[ "$1" = reboot ] && echo "SYSTEMCTL reboot" && exit 0\nexit 3\n' >"$w/stub2/systemctl"
chmod +x "$w/stub2/systemctl"
has "Root ext4: systemctl reboot statt bashclub-be" "SYSTEMCTL reboot" "$(PATH=$w/stub2:$PATH BASHCLUB_UPDATES_ROOTFS=ext4 u now)"
mv "$w/stub/bashclub-be" "$w/bashclub-be.weg"
has "ohne bashclub-be: systemctl reboot" "SYSTEMCTL reboot" "$(PATH=$w/stub2:$PATH u now)"
mv "$w/bashclub-be.weg" "$w/stub/bashclub-be"
echo REBOOT=never >"$w/u.conf"
has "never meldet nur" "REBOOT=never: nur gemeldet" "$(u reboot-check)"
rm "$w/need"
u reboot-check >/dev/null
if [ ! -e "$w/lib/needed-since" ] && [ ! -e "$w/lib/notified" ]; then ok "Zustand nach dem Neustart geräumt"; else bad "Zustand nach dem Neustart geräumt"; fi
has "now ohne Grund tut nichts" "Kein Neustart nötig" "$(u now)"
echo REBOOT_DEADLINE=7x >"$w/u.conf"
has "ungültige Frist abgewiesen" "ungültige Dauer" "$(u reboot-check)"
window -5
BASHCLUB_UPDATES_ROOT=$w/root u apply >/dev/null
has "window: Timer zum Fensterbeginn und alle 15 min" "OnCalendar=\*:0/15" "$(cat "$w/root/etc/systemd/system/bashclub-reboot.timer.d/50-bashclub-updates.conf")"

echo "== bashclub-updates: $failed Fehler"
[ "$failed" -eq 0 ]
