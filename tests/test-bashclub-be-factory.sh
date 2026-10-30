#!/bin/sh
# bashclub-be factory-reset (Werkseinstellung, bashclub-os#31) ohne ZFS:
# zfs, zpool, mount, findmnt, id und hostname sind Attrappen. Der Zustand
# der Attrappe liegt in Dateien: ds (Dataset <Tab> org.bashclub:be),
# snaps (Snapshot <Tab> Art), features (Pool-Features <Tab> Zustand),
# compat (Kompatibilitätsdatei der Werkseinstellung), bootfs.
# Geprüft: Abbruch ohne Snapshot, ohne Bestätigung, bei Einspruch aus
# factory-reset.d und bei Pool-Features, die das ZFS der Werkseinstellung
# nicht kennt (Klon wieder gelöscht); neues BE aus @werkseinstellung, alte
# BEs zum Löschen markiert (--keep-old: nicht), bootfs ohne Probe-fähiges
# ZBM; prune lässt @werkseinstellung stehen. Der Weg mit Aktualisierung
# (chroot) läuft im E2E-Test.
set -u
cd "$(dirname "$0")/.." || exit 1
w=$(mktemp -d)
trap 'rm -rf "$w"' EXIT
mkdir -p "$w/stub" "$w/st" "$w/run" "$w/hooks"
be=packages/bashclub-boot-env/bashclub-be

cat >"$w/stub/zfs" <<S
#!/bin/sh
d=$w
S
cat >>"$w/stub/zfs" <<'S'
echo "zfs $*" >>"$d/calls"
prop() { awk -F '\t' -v n="$1" '$1 == n {print $2}' "$d/ds" "$d/snaps"; }
case "$1" in
list)
	case "$*" in
	*"-t snapshot -o name,org.bashclub:be"*) eval "last=\${$#}"; awk -F '\t' -v p="$last@" 'index($1, p) == 1 {print $1 "\t" $2}' "$d/snaps" ;;
	*"-t snapshot -o name -r"*) cut -f1 "$d/snaps" ;;
	*"-o name,org.bashclub:be -d 1"*) echo "rpool/ROOT	-"; cat "$d/ds" ;;
	*"-o name -d 1"*) echo rpool/ROOT; cut -f1 "$d/ds" ;;
	esac
	;;
get)
	eval "last=\${$#}"
	case "$*" in
	*" used "*) echo 1.5G ;;
	*org.bashclub:be*) v=$(prop "$last"); echo "${v:--}" ;;
	*origin*) echo - ;;
	esac
	;;
set) n=${2#*=}; awk -F '\t' -v OFS='\t' -v t="$3" -v v="$n" '$1 == t {$2 = v} 1' "$d/ds" >"$d/ds.n" && mv "$d/ds.n" "$d/ds" ;;
inherit) awk -F '\t' -v OFS='\t' -v t="$3" '$1 == t {$2 = "-"} 1' "$d/ds" >"$d/ds.n" && mv "$d/ds.n" "$d/ds" ;;
clone) eval "last=\${$#}"; printf '%s\tfactory\n' "$last" >>"$d/ds" ;;
destroy)
	eval "last=\${$#}"
	if [ "$last" = rpool/ROOT/debian@werkseinstellung ]; then echo "dataset is busy (hold)" >&2; exit 1; fi
	awk -F '\t' -v t="$last" '$1 != t' "$d/ds" >"$d/ds.n" && mv "$d/ds.n" "$d/ds"
	awk -F '\t' -v t="$last" '$1 != t' "$d/snaps" >"$d/snaps.n" && mv "$d/snaps.n" "$d/snaps"
	;;
holds) echo "$2	bashclub-werkseinstellung	Thu Oct 30 12:00 2026" ;;
esac
exit 0
S
cat >"$w/stub/zpool" <<S
#!/bin/sh
d=$w
case "\$*" in
"list -H -o name,bootfs") printf 'rpool\t%s\n' "\$(cat \$d/bootfs)" ;;
"get -H -o property,value all rpool") sed 's/^/feature@/' "\$d/features" ;;
"get -H -o value bootfs rpool") cat "\$d/bootfs" ;;
"set bootfs="*) echo "\${2#bootfs=}" >"\$d/bootfs" ;;
esac
exit 0
S
# mount: Inhalt der Werkseinstellung (Kompatibilitätsdatei) einhängen
cat >"$w/stub/mount" <<S
#!/bin/sh
eval "last=\\\${\$#}"
mkdir -p "\$last/usr/share/zfs/compatibility.d"
[ ! -f $w/compat ] || cp $w/compat "\$last/usr/share/zfs/compatibility.d/openzfs-2.3"
S
# shellcheck disable=SC2016 # Text der Attrappe
printf '#!/bin/sh\neval "last=\\${$#}"\nrm -rf "$last/usr"\n' >"$w/stub/umount"
cat >"$w/stub/findmnt" <<'S'
#!/bin/sh
case "$*" in *FSTYPE*) echo zfs ;; *) echo rpool/ROOT/debian ;; esac
S
printf '#!/bin/sh\necho 0\n' >"$w/stub/id"
printf '#!/bin/sh\necho testhost\n' >"$w/stub/hostname"
printf '#!/bin/sh\nexit 0\n' >"$w/stub/logger"
chmod +x "$w"/stub/*
PATH=$w/stub:$PATH
export BASHCLUB_BE_CONF="$w/none.conf" BASHCLUB_BE_STATE="$w/st" BASHCLUB_BE_LIB="$w/lib" BASHCLUB_BE_RUN="$w/run" \
	BASHCLUB_BE_FACTORY_DIRS="$w/hooks"

# Ausgangslage: BE debian mit Werkseinstellung und apt-Snapshots, ein
# Rückfall-BE, ein von Hand geklontes BE
reset_state() {
	printf 'rpool/ROOT/debian\t-\nrpool/ROOT/fallback-1\tfallback\nrpool/ROOT/test\t-\n' >"$w/ds"
	printf 'rpool/ROOT/debian@werkseinstellung\tfactory\nrpool/ROOT/debian@apt-1\tapt\nrpool/ROOT/debian@apt-2\tapt\n' >"$w/snaps"
	printf 'async_destroy\tenabled\nbookmarks\tactive\n' >"$w/features"
	printf '# OpenZFS 2.3\nasync_destroy\nbookmarks\nembedded_data\n' >"$w/compat"
	echo rpool/ROOT/debian >"$w/bootfs"
	rm -f "$w/calls" "$w/st/no-probe" "$w/hooks"/*
}

failed=0
ok() { echo "OK     $1"; }
bad() { echo "FEHLER $1"; failed=$((failed + 1)); }
clones() { grep -c '	factory$' "$w/ds"; }

reset_state
sed -i '/@werkseinstellung/d' "$w/snaps"
out=$(sh $be factory-reset --yes --no-upgrade --no-reboot 2>&1)
if [ $? = 1 ] && printf '%s' "$out" | grep -q 'kein Snapshot @werkseinstellung' && [ "$(clones)" = 0 ]; then
	ok "ohne @werkseinstellung: Abbruch"
else bad "ohne Snapshot: $out"; fi

reset_state
out=$(sh $be factory-reset --no-upgrade --no-reboot </dev/null 2>&1)
if [ $? = 1 ] && printf '%s' "$out" | grep -q 'Bestätigung nötig' && [ "$(clones)" = 0 ]; then
	ok "ohne Bestätigung (kein Terminal, ohne --yes): Abbruch, nichts angelegt"
else bad "ohne Bestätigung: $out"; fi

reset_state
printf '#!/bin/sh\necho "Havora: havora factory-reset verwenden"\nexit 1\n' >"$w/hooks/50-havora"
chmod +x "$w/hooks/50-havora"
out=$(sh $be factory-reset --yes --no-upgrade --no-reboot 2>&1)
if [ $? = 1 ] && printf '%s' "$out" | grep -q 'abgelehnt (50-havora): Havora: havora factory-reset verwenden' && [ "$(clones)" = 0 ]; then
	ok "Einspruch aus factory-reset.d: Abbruch mit Grund"
else bad "Einspruch: $out"; fi

reset_state
printf 'fast_dedup\tenabled\n' >>"$w/features"
out=$(sh $be factory-reset --yes --no-upgrade --no-reboot 2>&1)
if [ $? = 1 ] && printf '%s' "$out" | grep -q 'Features, die das ZFS der Werkseinstellung nicht kennt: fast_dedup' &&
	printf '%s' "$out" | grep -q -- '--upgrade' && [ "$(clones)" = 0 ] && [ "$(cat "$w/bootfs")" = rpool/ROOT/debian ]; then
	ok "Pool-Feature neuer als die Werkseinstellung: Abbruch, Klon gelöscht, Hinweis auf --upgrade"
else bad "Pool-Features: $out / $(cat "$w/ds")"; fi
out=$(sh $be factory-reset --check 2>&1)
if printf '%s' "$out" | grep -q 'Werkseinstellung: rpool/ROOT/debian@werkseinstellung (hält 1.5G fest)' &&
	printf '%s' "$out" | grep -q 'nicht kennt: fast_dedup'; then
	ok "--check meldet Snapshot, Platz und unbekannte Features"
else bad "--check: $out"; fi

reset_state
rm -f "$w/compat"
out=$(sh $be factory-reset --yes --no-upgrade --no-reboot 2>&1)
if [ $? = 1 ] && printf '%s' "$out" | grep -q 'compatibility.d fehlt' && [ "$(clones)" = 0 ]; then
	ok "ZFS der Werkseinstellung ohne Kompatibilitätsdateien: Abbruch"
else bad "ohne compatibility.d: $out"; fi

reset_state
out=$(sh $be factory-reset --yes --no-upgrade --no-reboot 2>&1)
rc=$?
new=$(awk -F '\t' '$2 == "factory" {print $1}' "$w/ds")
if [ $rc = 0 ] && [ -n "$new" ] && grep -q "zfs clone -o canmount=noauto -o mountpoint=/ -o org.bashclub:be=factory rpool/ROOT/debian@werkseinstellung $new" "$w/calls" &&
	[ "$(cat "$w/bootfs")" = "$new" ] && [ -e "$w/st/no-probe" ] &&
	grep -qx 'rpool/ROOT/debian	discard' "$w/ds" && grep -qx 'rpool/ROOT/test	discard' "$w/ds" &&
	grep -qx 'rpool/ROOT/fallback-1	fallback' "$w/ds" && ! grep -q 'zfs rollback' "$w/calls" &&
	printf '%s' "$out" | grep -q "Beim nächsten Neustart startet $new"; then
	ok "neues BE aus @werkseinstellung, bootfs (ohne Probe-ZBM), alte BEs markiert, kein rollback"
else bad "Werkseinstellung: $out / $(cat "$w/ds") / bootfs $(cat "$w/bootfs")"; fi
case $new in rpool/ROOT/werkseinstellung-*) ok "Name $new" ;; *) bad "Name $new" ;; esac

reset_state
sh $be factory-reset --yes --no-upgrade --no-reboot --keep-old >/dev/null 2>&1
if ! grep -q discard "$w/ds" && [ "$(clones)" = 1 ]; then ok "--keep-old: alte BEs bleiben"; else bad "--keep-old: $(cat "$w/ds")"; fi

reset_state
new=$(sh $be factory-reset --prepare --yes --no-upgrade 2>/dev/null | tail -n 1)
if [ "$(cat "$w/bootfs")" = rpool/ROOT/debian ] && ! grep -q discard "$w/ds" && grep -q "^$new	factory" "$w/ds"; then
	ok "--prepare: BE angelegt, nicht aktiviert"
else bad "--prepare: $new / $(cat "$w/ds")"; fi
if sh $be factory-reset --activate "$new" --no-reboot >/dev/null 2>&1 && [ "$(cat "$w/bootfs")" = "$new" ] && grep -q discard "$w/ds"; then
	ok "--activate: vorbereitetes BE aktiviert"
else bad "--activate: $(cat "$w/ds")"; fi
reset_state
if ! sh $be factory-reset --activate rpool/ROOT/test --no-reboot >/dev/null 2>&1 && [ "$(cat "$w/bootfs")" = rpool/ROOT/debian ]; then
	ok "--activate lehnt BE ab, das nicht aus der Werkseinstellung stammt"
else bad "--activate fremdes BE"; fi

reset_state
printf 'KEEP_APT=0\n' >"$w/keep.conf"
BASHCLUB_BE_CONF="$w/keep.conf" sh $be prune >/dev/null 2>&1
if grep -q '@werkseinstellung' "$w/snaps" && ! grep -q '@apt-' "$w/snaps"; then
	ok "prune löscht apt-Snapshots, @werkseinstellung bleibt"
else bad "prune: $(cat "$w/snaps")"; fi

out=$(sh $be status 2>/dev/null | grep '^Werkseinstellung')
case $out in *"rpool/ROOT/debian@werkseinstellung, hält 1.5G fest (Hold: bashclub-werkseinstellung)"*) ok "status: $out" ;; *) bad "status: $out" ;; esac

[ "$failed" = 0 ] || { echo "$failed Fehler"; exit 1; }
