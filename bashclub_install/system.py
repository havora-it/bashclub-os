"""Dateien der Pakete bashclub-base, bashclub-branding-default und
bashclub-archive-keyring (ADR 0010: alles, was von uns ins System kommt, kommt
per apt und wird mit apt aktuell gehalten).

Die Texte der Begrüßung (motd) und der Befehle sind übersetzt. Je Sprache
entsteht eine Fassung unter /usr/lib/bashclub/l10n/<sprache>/; kleine Weichen
in /etc/update-motd.d und /usr/sbin wählen zur Laufzeit die Sprache des
Systems (LANG der Sitzung, sonst /etc/default/locale, sonst Englisch).
Name und Farbe der Marke liest die Begrüßung aus dem Branding-Paket
(/usr/share/bashclub/branding.sh), damit havora-branding sie ersetzen kann.

  python3 -m bashclub_install.system <ausgabe> <mok.der>
schreibt <ausgabe>/{bashclub-base,bashclub-branding-default,bashclub-archive-keyring}
(ohne DEBIAN/control; das ergänzt packages/build.sh).
"""

import shlex
import sys
from pathlib import Path

from bashclub_install import i18n, product, secureboot
from bashclub_install.i18n import _

SHARE = Path(__file__).resolve().parent.parent
# Name aus product.env; im Branding-Paket als branding.sh, damit es tauschbar ist
BRAND_NAME = product.NAME
BRANDING = "/usr/share/bashclub/branding.sh"
L10N = "/usr/lib/bashclub/l10n"
KEYONLY = "/usr/sbin/bashclub-ssh-keyonly"
MOK_ENROLL = "/usr/sbin/bashclub-mok-enroll"
WIFI_SETUP = "/usr/sbin/bashclub-wifi-setup"
MOK_TARGET = "/usr/share/bashclub/mok.der"
WIFI_PACKAGES = ["wpasupplicant", "wireless-regdb", "iw"]
# Treiber → Firmware-Paket (non-free-firmware) für bashclub-wifi-setup
WIFI_FIRMWARE = (("iwlwifi", "firmware-iwlwifi"), ("rtw88_*|rtw89_*|rtl8xxxu|rtl8188*|rtl8192*|rtl8723*|rtl8821*|rtl8822*|r8188eu", "firmware-realtek"),
                 ("ath9k*|ath10k*|ath11k*|ath12k*|carl9170", "firmware-atheros"),
                 ("brcmfmac*|brcmsmac", "firmware-brcm80211"), ("mt76*|mt79*", "firmware-mediatek"))
# motd-Skripte und Befehle, die es je Sprache gibt
MOTD = ("20-bashclub", "30-bashclub-be", "40-bashclub-mok", "45-bashclub-wifi", "50-bashclub-ssh")
COMMANDS = (KEYONLY, MOK_ENROLL, WIFI_SETUP)

ORANGE, RED, BOLD, RESET = "\033[38;5;208m", "\033[1;31m", "\033[1m", "\033[0m"
# Rückfall des Probe-Boots (bashclub-boot-env schreibt die Datei)
PROBE_FAILED = "/var/lib/bashclub-be/probe-failed"
# Ruhiger Start: Kernel-Zeile der Boot Environments (org.zfsbootmenu:commandline).
# quiet/loglevel=3: keine Kernelmeldungen außer kritischen, systemd meldet nur
# Fehler; splash: Plymouth; vt.global_cursor_default=0: kein blinkender Cursor
# zwischen ZFSBootMenu und Plymouth (für Anmeldung und Notfall-Shell schalten
# ihn die Drop-ins CURSOR_UNITS wieder ein)
BOOT_CMDLINE = "quiet splash loglevel=3 vt.global_cursor_default=0"
# Stand des ruhigen Starts; Marke org.bashclub:quiet-boot auf <pool>/ROOT
QUIET_BOOT_VERSION = 1
QUIET_BOOT = "/usr/lib/bashclub/quiet-boot"
CURSOR_UNITS = ("getty@.service", "emergency.service", "rescue.service")


def _table(rows, width):
    """Tabelle Bezeichnung → Text, Bezeichnung in der Akzentfarbe ($a)."""
    return "".join(f"printf '   %s%s%s%s\\n' \"$a\" {shlex.quote(f'{label:<{width}}')} \"$r\" {shlex.quote(text)}\n"
                   for label, text in rows)


def _box(title, lines, color="$a"):
    """Kasten in der Akzentfarbe ($a; Fehler: $e), Breite nach dem längsten
    Text (lateinische Schrift); Shell-Befehle, danach eine Leerzeile."""
    width = max(len(line) for line in lines) + 2
    top = f"── {title} " + "─" * (width - len(title) - 4)
    c = f'\"{color}\"'.replace("\\", "")
    out = f"printf '   %s┌%s┐%s\\n' {c} {shlex.quote(top)} \"$r\"\n"
    out += "".join(f"printf '   %s│%s %s %s│%s\\n' {c} \"$r\" {shlex.quote(f'{line:<{width - 2}}')} {c} \"$r\"\n"
                   for line in lines)
    return out + f"printf '   %s└%s┘%s\\n\\n' {c} {shlex.quote('─' * width)} \"$r\"\n"


def _brand():
    """Kopf jedes motd-Skripts: Marke mit den bashclub-Standardwerten,
    darüber branding.sh des Branding-Pakets. Dort einstellbar: BRAND_NAME,
    BRAND_ACCENT und BRAND_ERROR (SGR-Parameter, z. B. 38;5;222), die drei
    Zeilen der Bildmarke BRAND_LOGO_1–3 (@A@ Akzent, @R@ zurücksetzen) und
    BRAND_SSH_HINT=no (kein SSH-Kasten, wenn das Produkt SSH selbst regelt)."""
    a, r = "@A@", "@R@"
    return (f"BRAND_NAME={shlex.quote(BRAND_NAME)}\n"
            "BRAND_ACCENT='38;5;208' BRAND_ERROR='1;31' BRAND_SSH_HINT=yes\n"
            f"BRAND_LOGO_1='╭───────╮' BRAND_LOGO_2='│{r}  {a}>{r}_   {a}│' BRAND_LOGO_3='╰───────╯'\n"
            f"[ -r {BRANDING} ] && . {BRANDING}\n"
            "a=$(printf '\\033[%sm' \"$BRAND_ACCENT\") e=$(printf '\\033[%sm' \"$BRAND_ERROR\") r=$(printf '\\033[0m')\n")


def motd():
    """Begrüßung in der aktuellen Sprache: ein Skript mit Logo, Name der Marke
    und Debian-Version und den Hinweisen passend zu UEFI oder BIOS (zur
    Laufzeit erkannt), dazu die Kästen für SSH (solange sshd Passwörter
    annimmt), Secure Boot (solange der Schlüssel fehlt) und WLAN. ANSI-Farben,
    lesbar auf hellem und dunklem Grund. Ergebnis: {Name: Inhalt}."""
    network = (_("Netzwerk"), "sudo nmtui")
    uefi = [network, (_("UEFI-Setup"), _("ZFSBootMenu: Esc, dann Strg+X → Reboot to UEFI Firmware")),
            (_("Speichertest"), _("ZFSBootMenu: Esc, dann Strg+X → Speichertest"))]
    bios = [network, (_("Speichertest"), _("beim Start Umschalt halten, dann memtest eintippen"))]
    width = max(len(label) for label, _text in uefi + bios) + 3
    welcome = ("#!/bin/sh\n# bashclub-base: Begrüßung, Hinweise passend zu UEFI oder BIOS\n" + _brand() +
               "logo() { printf '%s' \"$1\" | sed -e \"s/@A@/$a/g\" -e \"s/@R@/$r/g\"; }\n"
               "suite=$(. /etc/os-release 2>/dev/null && echo \"$VERSION_CODENAME\")\n"
               "if [ -d /sys/firmware/efi ]; then\n"
               "\tfw=UEFI\n"
               "\tsb=$(od -An -t u1 -j4 -N1 /sys/firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c"
               " 2>/dev/null | tr -d ' ')\n"
               "\t[ \"$sb\" = 1 ] && fw=\"UEFI · Secure Boot\"\n"
               "else\n\tfw=BIOS\nfi\n"
               "printf '\\n   %s%s%s\\n' \"$a\" \"$(logo \"$BRAND_LOGO_1\")\" \"$r\"\n"
               "printf '   %s%s%s   \\033[1m%s\\033[0m (%s)\\n' \"$a\" \"$(logo \"$BRAND_LOGO_2\")\" \"$r\" \"$BRAND_NAME\" \"$suite\"\n"
               "printf '   %s%s%s   %s · %s\\n\\n' \"$a\" \"$(logo \"$BRAND_LOGO_3\")\" \"$r\" "
               f"{shlex.quote(_('Root auf ZFS mit ZFSBootMenu'))} \"$fw\"\n"
               f"if [ \"$fw\" = BIOS ]; then\n{_table(bios, width)}"
               f"else\n{_table(uefi, width)}fi\necho\n")
    box = _box("SSH", [_("Anmeldung per Passwort ist noch erlaubt."),
                       _("Nach ssh-copy-id abschalten:") + "  sudo bashclub-ssh-keyonly"])
    ssh = ("#!/bin/sh\n# bashclub-base: Hinweis, solange SSH Passwörter annimmt (BRAND_SSH_HINT=no: nie)\n"
           + _brand() + "[ \"$BRAND_SSH_HINT\" = no ] && exit 0\n"
           "if sshd -T 2>/dev/null | grep -qi '^passwordauthentication yes'; then\n"
           f"{box}fi\n")
    mok_box = _box(_("Secure Boot"), [_("Der bashclub-Schlüssel ist nicht eingeschrieben. Wird Secure Boot"),
                                       _("eingeschaltet, startet das System nicht mehr:") + "  sudo bashclub-mok-enroll"])
    mok = ("#!/bin/sh\n# bashclub-base: Hinweis, solange der bashclub-Schlüssel (MOK) fehlt (nur UEFI)\n"
           + _brand() + f"if [ -d /sys/firmware/efi ] && [ -f {MOK_TARGET} ] && "
           f"mokutil --test-key {MOK_TARGET} 2>/dev/null | grep -q 'is not enrolled'; then\n"
           f"{mok_box}fi\n")
    wifi_box = _box(_("WLAN"), [_("WLAN-Karte erkannt, die Unterstützung fehlt:") + "  sudo bashclub-wifi-setup"])
    wifi = ("#!/bin/sh\n# bashclub-base: Hinweis, wenn WLAN-Hardware da ist, wpasupplicant aber fehlt\n"
            + _brand() + f"if ! dpkg -s wpasupplicant >/dev/null 2>&1 && {WIFI_SETUP} --detect >/dev/null 2>&1; then\n"
            f"{wifi_box}fi\n")
    fallback = _("Start nach dem Update gescheitert, es läuft der vorige Stand.")
    be_lines = [fallback, _("Details:") + "  bashclub-be status", _("Danach quittieren:") + "  sudo bashclub-be ack"]
    be = ("#!/bin/sh\n# bashclub-base: Hinweis nach einem Rückfall des Probe-Boots (bashclub-be), bis er\n"
          "# quittiert ist; --issue: Fassung für /etc/issue.d (agetty), schreibt bashclub-be\n"
          f"[ -s {PROBE_FAILED} ] || exit 0\n" + _brand() +
          "if [ \"${1:-}\" = --issue ]; then\n"
          f"\tcat <<'EOF'\n\\e{{red}}\\e{{bold}}  ! {fallback}\\e{{reset}}\n    bashclub-be status\n\nEOF\n"
          f"else\n{_box(_('Rückfall'), be_lines, '$e')}fi\n")
    return {"20-bashclub": welcome, "30-bashclub-be": be, "40-bashclub-mok": mok, "45-bashclub-wifi": wifi, "50-bashclub-ssh": ssh,
            Path(KEYONLY).name: keyonly(), Path(MOK_ENROLL).name: mok_enroll(), Path(WIFI_SETUP).name: wifi_setup()}


def wifi_setup():
    """Befehl bashclub-wifi-setup: WLAN-Unterstützung nachinstallieren (z. B.
    nach dem Einbau einer Karte). Erkennt WLAN über die Hardware-IDs (modalias →
    Kernelmodul), auch wenn der Treiber mangels Firmware noch keine Schnittstelle
    hat; installiert wpasupplicant, wireless-regdb, iw und die Firmware zum
    Treiber, lädt den Treiber neu. --detect: nur prüfen (Rückgabe 0 = WLAN da)."""
    msgs = {"root": _("Bitte mit sudo aufrufen."),
            "none": _("Keine WLAN-Hardware erkannt."),
            "done": _("WLAN-Unterstützung installiert. Verbinden: sudo nmtui oder nmcli device wifi connect <SSID> --ask")}
    q = {k: shlex.quote(v) for k, v in msgs.items()}
    cases = "".join(f"\t{pattern}) echo {package} ;;\n" for pattern, package in WIFI_FIRMWARE)
    return f"""#!/bin/sh
# {BRAND_NAME}: WLAN-Unterstützung nachinstallieren (bashclub-base)
set -eu
root=${{BASHCLUB_ROOT:-}}
firmware() {{ # Kernelmodul → Firmware-Paket
	case "$1" in
{cases}	esac
}}
# Module der vorhandenen Hardware (PCI, USB), auch ohne geladenen Treiber
modules=$(cat "$root"/sys/bus/pci/devices/*/modalias "$root"/sys/bus/usb/devices/*/modalias 2>/dev/null |
	xargs -r -n1 modprobe -q --resolve-alias 2>/dev/null | sort -u)
wifi=""
for dev in "$root"/sys/class/net/*; do
	if [ -e "$dev/wireless" ] || [ -e "$dev/phy80211" ]; then wifi=yes; fi
done
packages=""
for m in $modules; do
	p=$(firmware "$m")
	if [ -n "$p" ]; then
		wifi=yes
		packages="$packages $p"
	fi
done
if [ -z "$wifi" ]; then
	[ "${{1:-}}" = --detect ] || echo {q['none']}
	exit 1
fi
[ "${{1:-}}" = --detect ] && exit 0
if [ "$(id -u)" != 0 ]; then
	echo {q['root']} >&2
	exit 1
fi
# shellcheck disable=SC2086
DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends {" ".join(WIFI_PACKAGES)} $packages
for m in $modules; do
	if [ -n "$(firmware "$m")" ]; then modprobe -r "$m" 2>/dev/null || true; modprobe "$m" || true; fi
done
systemctl restart NetworkManager
echo {q['done']}
"""


def mok_enroll():
    """Befehl bashclub-mok-enroll: bashclub-Schlüssel vormerken; beim nächsten
    Start im MokManager bestätigen. Nötig, falls er bei der Installation nicht
    eingeschrieben wurde (z. B. ohne shim gestartet)."""
    msgs = {"root": _("Bitte mit sudo aufrufen."),
            "bios": _("Ohne UEFI gibt es kein Secure Boot; nichts zu tun."),
            "already": _("Der bashclub-Schlüssel ist bereits eingeschrieben."),
            "done": _("Vorgemerkt. Beim nächsten Neustart im blauen MokManager:") + "\n" + secureboot.steps()}
    q = {k: shlex.quote(v) for k, v in msgs.items()}
    return f"""#!/bin/sh
# {BRAND_NAME}: bashclub-Schlüssel (MOK) einschreiben (bashclub-base)
set -eu
cert={MOK_TARGET}
if [ "$(id -u)" != 0 ]; then
	echo {q['root']} >&2
	exit 1
fi
if [ ! -d /sys/firmware/efi ]; then
	echo {q['bios']}
	exit 0
fi
if mokutil --test-key "$cert" | grep -q 'is already enrolled'; then
	echo {q['already']}
	exit 0
fi
printf '%s\\n%s\\n' {secureboot.MOK_PASSWORD} {secureboot.MOK_PASSWORD} | mokutil --import "$cert"
echo {q['done']}
"""


def keyonly():
    """Befehl bashclub-ssh-keyonly: Passwort-Anmeldung per SSH abschalten, nur
    wenn ein Schlüssel hinterlegt ist (sonst sperrte man sich aus); prüft die
    Konfiguration, lädt sshd neu. Danach verschwindet der Hinweis der motd.
    BASHCLUB_ROOT: anderes Wurzelverzeichnis (Tests)."""
    msgs = {"root": _("Bitte mit sudo aufrufen."),
            "nokey": _("Kein SSH-Schlüssel hinterlegt (authorized_keys von root oder einem Benutzer). "
                       "Erst ssh-copy-id, dann erneut; ohne Schlüssel sperrt man sich aus. --force übergeht das."),
            "done": _("Passwort-Anmeldung per SSH ist abgeschaltet. Neue Anmeldung mit Schlüssel testen, "
                      "bevor diese Sitzung geschlossen wird."),
            "already": _("Passwort-Anmeldung per SSH ist bereits abgeschaltet.")}
    q = {k: shlex.quote(v) for k, v in msgs.items()}
    return f"""#!/bin/sh
# {BRAND_NAME}: Passwort-Anmeldung per SSH abschalten (bashclub-base)
set -eu
root=${{BASHCLUB_ROOT:-}}
conf=$root/etc/ssh/sshd_config.d/50-bashclub-install.conf
# Name bis 2026-12-19; sortierte vor fremden Drop-ins (freehold-core#193)
old=$root/etc/ssh/sshd_config.d/00-bashclub.conf
if [ -z "$root" ] && [ "$(id -u)" != 0 ]; then
	echo {q['root']} >&2
	exit 1
fi
if [ -f "$old" ] && [ ! -e "$conf" ]; then mv "$old" "$conf"; fi
if grep -q '^PasswordAuthentication no' "$conf" 2>/dev/null; then
	echo {q['already']}
	exit 0
fi
keys=0
for f in "$root"/root/.ssh/authorized_keys "$root"/home/*/.ssh/authorized_keys; do
	if [ -f "$f" ] && grep -qE '^(ssh-|ecdsa-|sk-)' "$f"; then keys=$((keys + 1)); fi
done
if [ "$keys" = 0 ] && [ "${{1:-}}" != --force ]; then
	echo {q['nokey']} >&2
	exit 1
fi
mkdir -p "$(dirname "$conf")"
touch "$conf"
sed -i -e '/^PasswordAuthentication /d' -e 's/^# bashclub-install: .*/# bashclub-install: nur Schlüssel (bashclub-ssh-keyonly)/' "$conf"
echo 'PasswordAuthentication no' >>"$conf"
if [ -z "$root" ]; then
	sshd -t
	systemctl reload ssh
fi
echo {q['done']}
"""


def issue(brand=BRAND_NAME):
    """Anmeldebildschirm der Konsole (agetty): Namenszug mit Debian-Version
    (\\S{VERSION_CODENAME} aus /etc/os-release), Rechner, Adressen. Ersetzt
    /etc/issue ganz (Diversion im Branding-Paket), damit nicht zusätzlich
    Debians Zeile erscheint."""
    return (f"\\e{{bold}}  >_ {brand} (\\S{{VERSION_CODENAME}})\\e{{reset}}   \\n · \\l\n"
            "  IPv4: \\4   IPv6: \\6\n\n")


# Sprache zur Laufzeit: LANG der Sitzung (auch über SSH mitgegeben), sonst die
# des Systems; pam_motd startet die Skripte ohne LANG
L10N_SH = f"""# bashclub-base: Sprache für Begrüßung und Befehle wählen
bashclub_lang() {{
	l=${{LC_ALL:-${{LC_MESSAGES:-${{LANG:-}}}}}}
	if [ -z "$l" ] || [ "$l" = C ] || [ "$l" = C.UTF-8 ] || [ "$l" = POSIX ]; then
		l=$(sed -n 's/^LANG=//p' /etc/default/locale 2>/dev/null | tr -d '"')
	fi
	l=${{l%%_*}}
	l=${{l%%.*}}
	[ -n "$l" ] && [ -d {L10N}/"$l" ] || l=en
	echo "$l"
}}
"""


def quiet_boot():
    """Bestehende Systeme (postinst von bashclub-base): Kernel-Zeile einmal um
    die Parameter des ruhigen Starts ergänzen, ohne Gesetztes zu ändern."""
    return f"""#!/bin/sh
# Ruhiger Start (bashclub-base): ergänzt org.zfsbootmenu:commandline des
# Boot-Pools (<pool>/ROOT und jedes BE mit eigenem Wert) um die Parameter
# des ruhigen Starts. Vorhandenes bleibt, auch ein eigener Wert desselben
# Parameters (loglevel=7 bleibt, nosplash verhindert splash). Danach steht
# org.bashclub:quiet-boot={QUIET_BOOT_VERSION} auf <pool>/ROOT, und es ergänzt nie wieder: Wer
# Parameter entfernt, behält das. --force ergänzt trotzdem.
#   {QUIET_BOOT} [--force]
set -eu
PARAMS="{BOOT_CMDLINE}"
VERSION={QUIET_BOOT_VERSION}
command -v zfs >/dev/null 2>&1 || exit 0
pool=$(zpool list -H -o name,bootfs 2>/dev/null | awk '$2 != "-" {{print $1; exit}}')
[ -n "$pool" ] || exit 0
root=$pool/ROOT
zfs list -H -o name "$root" >/dev/null 2>&1 || exit 0
done=$(zfs get -H -o value org.bashclub:quiet-boot "$root")
case $done in
[0-9]*) [ "$done" -lt "$VERSION" ] || [ "${{1:-}}" = --force ] || exit 0 ;;
esac
merge() {{
	line=$1
	for p in $PARAMS; do
		key=${{p%%=*}}
		found=no
		for t in $line; do
			case $t in "$key" | "$key"=* | "no$key") found=yes ;; esac
		done
		[ "$found" = yes ] || line="${{line:+$line }}$p"
	done
	printf '%s\n' "$line"
}}
if ! zfs get -H -r -t filesystem -s local -o name org.zfsbootmenu:commandline "$root" | grep -q .; then
	zfs set org.zfsbootmenu:commandline="$PARAMS" "$root"
	echo "quiet-boot: $root: $PARAMS"
fi
zfs get -H -r -t filesystem -s local -o name,value org.zfsbootmenu:commandline "$root" |
	while IFS="$(printf '\t')" read -r ds value; do
		new=$(merge "$value")
		[ "$new" = "$value" ] && continue
		zfs set org.zfsbootmenu:commandline="$new" "$ds"
		echo "quiet-boot: $ds: $new"
	done
zfs set org.bashclub:quiet-boot="$VERSION" "$root"
"""


CURSOR_DROPIN = """# Ruhiger Start (bashclub-base): vt.global_cursor_default=0 blendet den
# Cursor der Konsolen aus (kein Blinken zwischen ZFSBootMenu und Plymouth);
# für Anmeldung und Notfall-Shell wieder ein
[Service]
ExecStartPre=-/usr/bin/setterm --term linux --cursor on
"""


def dispatcher(name):
    return (f"#!/bin/sh\n# bashclub-base: {name} in der Sprache des Systems\n"
            f". {Path(L10N).parent}/l10n.sh\n"
            f"exec {L10N}/\"$(bashclub_lang)\"/{name} \"$@\"\n")


def languages():
    return ["de"] + sorted(p.stem for p in (SHARE / "po").glob("*.po"))


def _put(path, text, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, bytes):
        path.write_bytes(text)
    else:
        path.write_text(text)
    path.chmod(mode)


def roots(out, mok_cert):
    """Dateibäume der drei Pakete unter <out>."""
    out = Path(out)
    base = out / "bashclub-base"
    for language in languages():
        i18n.set_language(language)
        for name, text in motd().items():
            _put(base / L10N.lstrip("/") / language / name, text, 0o755)
    i18n.set_language("de")
    _put(base / "usr/lib/bashclub/l10n.sh", L10N_SH)
    for name in MOTD:
        _put(base / "etc/update-motd.d" / name, dispatcher(name), 0o755)
    for command in COMMANDS:
        _put(base / command.lstrip("/"), dispatcher(Path(command).name), 0o755)
    _put(base / "etc/bashclub/bashrc", (SHARE / "shell" / "bashrc").read_text())
    _put(base / MOK_TARGET.lstrip("/"), Path(mok_cert).read_bytes())
    _put(base / QUIET_BOOT.lstrip("/"), quiet_boot(), 0o755)
    for unit in CURSOR_UNITS:
        _put(base / "usr/lib/systemd/system" / f"{unit}.d" / "bashclub-cursor.conf", CURSOR_DROPIN)

    branding = out / "bashclub-branding-default"
    _put(branding / BRANDING.lstrip("/"), f"# Name der Marke für Begrüßung und Anmeldung (bashclub-branding-default)\n"
                                          f"BRAND_NAME={shlex.quote(BRAND_NAME)}\n")
    _put(branding / "etc/issue", issue())
    _put(branding / "etc/initramfs-tools/conf.d/splash", "FRAMEBUFFER=y\n")
    theme = branding / "usr/share/plymouth/themes/bashclub"
    for f in ("bashclub.plymouth", "bashclub.script"):
        _put(theme / f, (SHARE / "plymouth" / f).read_text())

    keyring = out / "bashclub-archive-keyring"
    _put(keyring / "usr/share/keyrings/bashclub-archive-keyring.gpg",
         (SHARE / "keys" / "bashclub-archive-keyring.gpg").read_bytes())
    return out


if __name__ == "__main__":
    roots(sys.argv[1], sys.argv[2])
