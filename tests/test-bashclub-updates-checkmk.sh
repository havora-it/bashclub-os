#!/bin/sh
# Checkmk-Local-Check von bashclub-updates: dpkg --audit meldet WARN, außer
# dpkg/apt/unattended-upgrades läuft gerade. dpkg und pgrep sind Attrappen.
set -u
cd "$(dirname "$0")/.." || exit 1
w=$(mktemp -d)
trap 'rm -rf "$w"' EXIT
mkdir -p "$w/stub"
cat >"$w/stub/dpkg" <<S
#!/bin/sh
[ -e "$w/audit" ] && cat "$w/audit"
exit 0
S
cat >"$w/stub/pgrep" <<S
#!/bin/sh
[ -e "$w/busy" ]
S
chmod +x "$w"/stub/*
PATH=$w/stub:$PATH
c() { sh packages/bashclub-updates/checkmk-local 2>&1; }

failed=0
ok() { echo "OK     $1"; }
bad() { echo "FEHLER $1"; failed=$((failed + 1)); }
has() {
	if printf '%s' "$3" | grep -q -- "$2"; then ok "$1"; else bad "$1"; fi
}

has "ohne Befund kein dpkg-Hinweis" '^[01] "OS-Updates" - [^d]' "$(c)"
cat >"$w/audit" <<A
The following packages are only half configured, probably due to problems
configuring them the first time.  The configuration should be retried using
dpkg --configure <package> or the configure menu option in dselect:
 needrestart          check which daemons need to be restarted after library upgrades
 libfoo1:amd64        Foo library
The following packages are only half installed, due to problems during
installation.  The installation can probably be completed by retrying it;
the packages can be removed using dselect or dpkg --remove:
 bar                  Bar tool
 baz                  Baz tool
A
has "dpkg --audit meldet WARN mit Anzahl" '^1 "OS-Updates" - dpkg unvollständig: 4 Paket(e)' "$(c)"
has "erste Paketnamen" 'bar baz libfoo1:amd64 …' "$(c)"
has "Abhilfe genannt" 'dpkg --configure -a' "$(c)"
touch "$w/busy"
has "laufende Installation ist OK" '^0 "OS-Updates" - automatisch, Paketinstallation läuft' "$(c)"

echo "== bashclub-updates checkmk-local: $failed Fehler"
[ "$failed" -eq 0 ]
