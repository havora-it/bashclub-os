"""Installation ausführen: Plan (Platten, Pools), Basissystem, Boot.

Pakete (bashclub-zfs-kernel, OpenZFS) und das ZFSBootMenu-Image kommen aus
lokalen Verzeichnissen, später aus apt.bashclub.org bzw. von der ISO.
Jede ESP des Boot-Pools bekommt dasselbe: shim + signiertes ZBM unter
EFI/bashclub und als Rückfall unter EFI/BOOT (startet ohne NVRAM-Eintrag),
für BIOS syslinux mit Kernel und initramfs von ZBM.
"""

import base64
import os
import shlex
import shutil
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

from bashclub_install import clock, console, network, plan, regions, secureboot
from bashclub_install.i18n import _

T = plan.TARGET
PACKAGES = ("bashclub-zfs-kernel", "openzfs-zfs-modules-", "openzfs-zfsutils", "openzfs-zfs-zed",
            "openzfs-zfs-initramfs", "openzfs-libnvpair3", "openzfs-libuutil3", "openzfs-libzfs7",
            "openzfs-libzfsbootenv1", "openzfs-libzpool7")
# plymouth: sein initramfs-Hook braucht fontconfig (fonts.conf, fc-match,
# fc-cache) und eine Schrift, ohne Empfehlungen nicht dabei; zstd für das initramfs
EXTRA = ["openssh-server", "network-manager", "plymouth", "systemd-timesyncd", "util-linux-extra", "fontconfig", "fonts-dejavu-core", "zstd", "shim-signed",
         # signiertes GRUB nur als Lader für den Speichertest (kein Bootloader)
         "grub-efi-amd64-signed", "mokutil", "efibootmgr", "syslinux",
         "syslinux-common", "dosfstools", "gdisk", "locales", "console-setup", "keyboard-configuration"]
# Werkzeuge für den Betrieb (Wunschliste Thorsten, 2026-10-24); dnsutils heißt
# in trixie bind9-dnsutils, curl kommt schon mit debootstrap
TOOLS = ["bash-completion", "vim", "htop", "net-tools", "bind9-dnsutils", "sudo", "gpg", "lsb-release", "wget",
         "apt-transport-https", "ssl-cert", "tmux", "jq"]
ZBM_FILES = ("zfsbootmenu.EFI", "vmlinuz-bootmenu", "initramfs-bootmenu.img")


BASHCLUB_KEYRING = "/usr/share/keyrings/bashclub-archive-keyring.gpg"
SHARE = Path(__file__).resolve().parent.parent
KEYRING_SOURCE = SHARE / "keys" / "bashclub-archive-keyring.gpg"
# Schlüssel des bashclub-Repos direkt vom Server (aktuell, auch nach einem
# Schlüsselwechsel); ohne Netz der Schlüssel von der ISO
KEYRING_URL = "https://apt.bashclub.org/gpg/bashclub.pub"
# Plymouth-Theme (vom ISO-Build mit Logo und Balken als PNG abgelegt)
PLYMOUTH_THEME = SHARE / "plymouth"
MEMTEST_EFI, MEMTEST_BIOS = "memtest86+x64.efi", "memtest86+x64.bin"
MEMTEST_GRUB = ("# bashclub-install: Speichertest (shim → GRUB → memtest86+), Eintrag „bashclub memtest“\n"
                "set timeout=0\n"
                f"search --no-floppy --file --set=root /memtest/{MEMTEST_EFI}\n"
                "menuentry \"Speichertest / Memory test (memtest86+)\" {\n"
                f"\tlinux /memtest/{MEMTEST_EFI}\n"
                "}\n")


def sources(config):
    """Paketquellen (deb822) des Zielsystems: Dateiname → Inhalt."""
    suite, mirror = config["suite"], config["mirror"]
    components = " ".join(config["components"])
    security = mirror.replace("/debian", "/debian-security") if mirror.endswith("/debian") else \
        "http://security.debian.org/debian-security"
    result = {"debian.sources":
              f"Types: deb\nURIs: {mirror}\nSuites: {suite} {suite}-updates\nComponents: {components}\n"
              "Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg\n\n"
              f"Types: deb\nURIs: {security}\nSuites: {suite}-security\nComponents: {components}\n"
              "Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg\n"}
    repo = config["bashclub_repo"]
    if repo["enabled"]:
        result["bashclub.sources"] = (
            f"# bashclub, Kanal {repo['channel']}\n"
            f"Types: deb\nURIs: {repo['url'].rstrip('/')}/{repo['channel']}/\nSuites: {suite}\nComponents: main\n"
            f"Signed-By: {BASHCLUB_KEYRING}\n")
    return result


def dearmor(text):
    """ASCII-Armor (-----BEGIN PGP PUBLIC KEY BLOCK-----) → binärer Schlüssel
    wie gpg --dearmor; ValueError, wenn es kein öffentlicher Schlüssel ist."""
    lines = text.strip().splitlines()
    if not lines or lines[0].strip() != "-----BEGIN PGP PUBLIC KEY BLOCK-----":
        raise ValueError("kein öffentlicher PGP-Schlüssel")
    body, started = [], False
    for line in lines[1:]:
        if line.startswith("-----END"):
            break
        if not started:
            started = not line.strip()               # Kopfzeilen bis zur Leerzeile
            continue
        if line.startswith("="):                      # Prüfsumme (CRC24)
            continue
        body.append(line.strip())
    data = base64.b64decode("".join(body))
    if not data:
        raise ValueError("leerer Schlüssel")
    return data


def bashclub_keyring(fetch=None):
    """(Schlüssel, Quelle): vom Server per HTTPS, sonst von der ISO."""
    def download():
        with urllib.request.urlopen(KEYRING_URL, timeout=15) as r:
            return r.read().decode()
    try:
        return dearmor((fetch or download)()), KEYRING_URL
    except (OSError, ValueError, UnicodeDecodeError):
        return KEYRING_SOURCE.read_bytes(), str(KEYRING_SOURCE)


def sshd_config(config):
    """root nie per Passwort. Passwort-Anmeldung nur, solange es keinen
    Schlüssel gibt: Dann kommt man nach der Installation per SSH drauf und
    legt den Schlüssel nach (z. B. ssh-copy-id)."""
    keys = config["ssh_authorized_keys"] or any(u["ssh_authorized_keys"] for u in config["users"])
    password = "no" if keys else "yes"
    why = "Schlüssel vorhanden" if keys else "noch kein Schlüssel; nach ssh-copy-id auf no stellen"
    return (f"# bashclub-install: {why}\nPasswordAuthentication {password}\nKbdInteractiveAuthentication no\n"
            "PermitRootLogin prohibit-password\n")


def _create_users(config, runner):
    for user in config["users"]:
        name = user["name"]
        argv = ["useradd", "--create-home", "--shell", "/bin/bash"]
        if user["sudo"]:
            argv += ["--groups", "sudo"]
        if user.get("password_hash"):
            argv += ["--password", user["password_hash"]]
        runner.chroot([*argv, name])
        if user["ssh_authorized_keys"]:
            _write(f"/home/{name}/.ssh/authorized_keys", "\n".join(user["ssh_authorized_keys"]) + "\n", 0o600)
            runner.chroot(["chown", "-R", f"{name}:{name}", f"/home/{name}/.ssh"])
            runner.chroot(["chmod", "700", f"/home/{name}/.ssh"])


# WLAN-Backend für NetworkManager (dort nur empfohlen, fehlte deshalb; gesehen
# 2026-10-24, Legion 5): auf Rechnern mit WLAN-Karte immer, auch nach einer
# Installation per Kabel
WIFI_PACKAGES = ["wpasupplicant", "wireless-regdb", "iw"]


def wifi_packages(config, sysfs=Path("/sys/class/net")):
    """WLAN-Pakete, wenn der Rechner eine WLAN-Karte hat oder WLAN eingestellt ist."""
    cards = sysfs.is_dir() and any((d / "wireless").exists() or (d / "phy80211").exists() for d in sysfs.iterdir())
    return WIFI_PACKAGES if cards or config["network"].get("wifi") else []


def microcode(cpuinfo, components):
    """Microcode-Paket zur CPU, nur mit non-free-firmware."""
    if "non-free-firmware" not in components:
        return []
    if "GenuineIntel" in cpuinfo:
        return ["intel-microcode"]
    if "AuthenticAMD" in cpuinfo:
        return ["amd64-microcode"]
    return []


def firmware(components, run=subprocess.run, modules=Path("/proc/modules")):
    """Firmware-Pakete für die Treiber, die im Live-System geladen sind (dort
    ist alle Firmware installiert): modinfo nennt die Dateien, dpkg das Paket.
    Nur mit non-free-firmware, wie bei d-i."""
    if "non-free-firmware" not in components or not modules.is_file():
        return []
    names = set()
    for line in modules.read_text().splitlines():
        result = run(["modinfo", "-F", "firmware", line.split()[0]], capture_output=True, text=True)
        names.update(result.stdout.split())
    if not names:
        return []
    # dpkg -S mit Muster: auch komprimierte Dateien (.zst, .xz); Rückgabe 1,
    # wenn einzelne Dateien in keinem Paket stecken
    result = run(["dpkg", "-S", *sorted(f"*/firmware/{n}*" for n in names)], capture_output=True, text=True)
    packages = set()
    for line in result.stdout.splitlines():
        if ": " in line:
            packages.update(p.strip() for p in line.split(": ", 1)[0].split(","))
    return sorted(p for p in packages if p.startswith("firmware-"))

class InstallError(Exception):
    pass


class Runner:
    """Führt Befehle aus und protokolliert sie; in Tests ersetzt."""

    def __init__(self, log):
        self.log = open(log, "a")

    def run(self, argv, input=None):
        self.log.write(f"$ {shlex.join(argv)}\n")
        self.log.flush()
        try:
            result = subprocess.run(argv, input=input, text=True, stdout=self.log, stderr=subprocess.STDOUT,
                                    env={**os.environ, "DEBIAN_FRONTEND": "noninteractive", "LC_ALL": "C.UTF-8"})
        except FileNotFoundError as e:
            raise InstallError(f"Programm fehlt: {argv[0]}") from e
        if result.returncode != 0:
            raise InstallError(f"{shlex.join(argv)} scheiterte ({result.returncode}), siehe {self.log.name}")

    def chroot(self, argv, input=None):
        self.run(["chroot", T, *argv], input=input)


def install(config, disks, packages_dir, zbm_dir, runner, out=print):
    packages = _package_files(Path(packages_dir))
    zbm = Path(zbm_dir)
    missing = [f for f in ZBM_FILES if not (zbm / f).is_file()]
    if missing:
        raise InstallError(f"{zbm_dir}: es fehlt {', '.join(missing)}")
    boot = next(p for p in config["pools"] if p["boot"])

    out(_("Hostid festlegen (gleich für Live-System und Installation)"))
    if not Path("/etc/hostid").exists():
        runner.run(["zgenhostid"])
    for step in config["hooks"]["pre_partition"]:
        runner.run(["sh", "-c", step])
    for step in plan.build(config, disks):
        if step.text:
            out(step.text)
        if step.argv:
            runner.run(step.argv)

    # Pflicht: bashclub-Schlüssel unter UEFI mit shim immer vormerken (der
    # Assistent erledigt das vorher; hier für die unbeaufsichtigte Installation)
    if secureboot.EFI.is_dir() and secureboot.MOKLIST.exists() and secureboot.MOK_CERT.is_file() \
            and not secureboot.enrolled(subprocess.run, secureboot.MOK_CERT):
        error = secureboot.queue(subprocess.run, secureboot.MOK_CERT)
        out(_("bashclub-Schlüssel vorgemerkt: beim ersten Start im MokManager bestätigen") if not error
            else _("Vormerken fehlgeschlagen:") + f" {error}")
    out(_("Uhrzeit per NTP stellen"))
    clock.sync(out)
    out(_("Debian {suite} nach {target} (debootstrap)").format(suite=config["suite"], target=T))
    runner.run(["debootstrap", "--include=ca-certificates,curl", config["suite"], T, config["mirror"]])
    shutil.copy("/etc/hostid", f"{T}/etc/hostid")
    _write_system_files(config)
    # Für apt im chroot; NetworkManager schreibt die Datei nach dem Start neu
    shutil.copy("/etc/resolv.conf", f"{T}/etc/resolv.conf", follow_symlinks=True)
    mounts = _bind_mounts(runner)
    try:
        out(_("Pakete: Kernel mit OpenZFS, shim, SSH"))
        firmware_packages = firmware(config["components"])
        if firmware_packages:
            out(_("Firmware für diese Hardware: {packages}").format(packages=", ".join(firmware_packages)))
        cache = Path(T, "var/cache/bashclub-install")
        cache.mkdir(parents=True, exist_ok=True)
        for f in packages:
            shutil.copy(f, cache)
        runner.chroot(["apt-get", "update", "-qq"])
        runner.chroot(["apt-get", "install", "-y", "-q", "--no-install-recommends",
                       *[f"/var/cache/bashclub-install/{f.name}" for f in packages], *EXTRA, *TOOLS,
                       *microcode(Path("/proc/cpuinfo").read_text(), config["components"]), *firmware_packages,
                       *wifi_packages(config),
                       # NetworkManager allein; ifupdown aus debootstrap würde Karten mitverwalten
                       "ifupdown-"])
        runner.chroot(["systemctl", "enable", "NetworkManager", "ssh"])
        runner.chroot(["locale-gen"])
        out(_("Benutzer anlegen"))
        _setup_shell(runner)
        _create_users(config, runner)
        _write_motd(config, runner)
        splash = _setup_plymouth(runner)
        runner.run(["zfs", "set", f"org.zfsbootmenu:commandline=quiet{' splash' if splash else ''}",
                    f"{boot['name']}/ROOT"])
        for step in config["hooks"]["post_install"]:
            runner.chroot(["sh", "-c", step])
        _write_first_boot(config)
        out(_("Bootfähig machen: jede ESP des Boot-Pools"))
        for index, name in enumerate(boot["disks"], 1):
            _setup_esp(config, name, index, zbm, runner)
        if Path("/sys/firmware/efi").is_dir() and "uefi" in config["firmware"]:
            # Im chroot: dort ist efibootmgr installiert, /sys mit den
            # EFI-Variablen eingebunden. Rückwärts, efibootmgr stellt den
            # neuesten Eintrag nach vorn; der Speichertest deshalb zuerst (hinten)
            if (zbm / MEMTEST_EFI).is_file():
                runner.chroot(["efibootmgr", "-q", "-c", "-d", os.path.realpath(boot["disks"][0]), "-p", "1",
                               "-L", "bashclub memtest", "-l", r"\EFI\memtest\shimx64.efi"])
            for index, name in reversed(list(enumerate(boot["disks"], 1))):
                runner.chroot(["efibootmgr", "-q", "-c", "-d", os.path.realpath(name), "-p", "1",
                               "-L", f"bashclub {index}", "-l", r"\EFI\bashclub\shimx64.efi"])
        # Alle Pools in die Cache-Datei des neuen Systems: zfs-import-cache
        # importiert sie beim Start (zfs-import-scan läuft nur ohne Cache)
        out(_("Pools in die Cache-Datei, initramfs neu bauen"))
        for pool in config["pools"]:
            runner.run(["zpool", "set", "cachefile=/etc/zfs/zpool.cache", pool["name"]])
        Path(T, "etc/zfs").mkdir(parents=True, exist_ok=True)
        shutil.copy("/etc/zfs/zpool.cache", f"{T}/etc/zfs/zpool.cache")
        runner.chroot(["update-initramfs", "-u", "-k", "all"])
    finally:
        for target in reversed(mounts):
            runner.run(["umount", "-l", target])

    out(_("Pools exportieren"))
    runner.run(["zfs", "umount", "-a"])
    for pool in reversed(config["pools"]):
        runner.run(["zpool", "export", pool["name"]])
    out(_("Fertig. Nach dem Neustart startet ZFSBootMenu das System."))


def _package_files(directory):
    files = sorted(directory.glob("*.deb"))
    chosen = []
    for prefix in PACKAGES:
        match = [f for f in files if f.name.startswith(prefix + ("_" if not prefix.endswith("-") else ""))]
        if not match:
            raise InstallError(f"{directory}: kein Paket {prefix}*.deb")
        chosen.append(match[-1])
    return chosen


def _write(path, text, mode=0o644):
    path = Path(T, path.lstrip("/"))
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, bytes):
        path.write_bytes(text)
    else:
        path.write_text(text)
    os.chmod(path, mode)


def _write_system_files(config):
    host = config["hostname"]
    _write("/etc/hostname", host + "\n")
    _write("/etc/hosts", f"127.0.0.1 localhost\n127.0.1.1 {host}\n::1 localhost ip6-localhost ip6-loopback\n")
    Path(T, "etc/apt/sources.list").unlink(missing_ok=True)
    for name, text in sources(config).items():
        _write(f"/etc/apt/sources.list.d/{name}", text)
    if config["bashclub_repo"]["enabled"]:
        key, origin = bashclub_keyring()
        _write(BASHCLUB_KEYRING, key)
        print(f"bashclub-Schlüssel aus {origin}", flush=True)
    connection = network.keyfile(config["network"])
    if connection:
        # Nur die gewählte Karte: keine automatischen Verbindungen für die übrigen
        _write("/etc/NetworkManager/system-connections/bashclub.nmconnection", connection, 0o600)
        _write("/etc/NetworkManager/conf.d/10-bashclub.conf",
               "# bashclub-install: nur die Verbindung „bashclub“, keine automatischen\n[main]\nno-auto-default=*\n")
    if config["ssh_authorized_keys"]:
        _write("/root/.ssh/authorized_keys", "\n".join(config["ssh_authorized_keys"]) + "\n", 0o600)
        os.chmod(Path(T, "root/.ssh"), 0o700)
    _write("/etc/ssh/sshd_config.d/00-bashclub.conf", sshd_config(config))
    _write("/etc/default/locale", f"LANG={config['locale']}\n")
    layout, variant = regions.split_keyboard(config["keyboard"])
    _write("/etc/default/keyboard", f'XKBMODEL="pc105"\nXKBLAYOUT="{layout}"\nXKBVARIANT="{variant}"\n'
           'XKBOPTIONS=""\nBACKSPACE="guess"\n')
    # Schrift mit allen lateinischen Sonderzeichen (ą, ł, ő, č …) auf der Konsole,
    # Größe passend zur Auflösung (auto: wie im Live-System gemessen)
    size = console.fontsize() if config["console_font"] == "auto" else config["console_font"]
    _write("/etc/default/console-setup", 'ACTIVE_CONSOLES="/dev/tty[1-6]"\nCHARMAP="UTF-8"\nCODESET="Uni2"\n'
           f'FONTFACE="Terminus"\nFONTSIZE="{size}"\n')
    # Gewählte Locale und en_US als Rückfall erzeugen
    locales = dict.fromkeys([config["locale"], "en_US.UTF-8"])
    _write("/etc/locale.gen", "".join(f"{name} UTF-8\n" for name in locales))
    Path(T, "etc/localtime").unlink(missing_ok=True)
    os.symlink(f"/usr/share/zoneinfo/{config['timezone']}", Path(T, "etc/localtime"))
    # Root liegt auf ZFS, ZFSBootMenu startet das Boot Environment; keine fstab-Einträge
    _write("/etc/fstab", "# Root und Datenpools hängt ZFS ein (bashclub-install)\n")


def _setup_plymouth(runner):
    """Startbild beim Debian-Start (bashclub-Theme); True, wenn eingerichtet.
    FRAMEBUFFER=y bringt die Grafiktreiber ins initramfs (früher Splash)."""
    if not (PLYMOUTH_THEME / "bashclub.plymouth").is_file():
        return False
    target = Path(T, "usr/share/plymouth/themes/bashclub")
    target.mkdir(parents=True, exist_ok=True)
    for f in PLYMOUTH_THEME.iterdir():
        shutil.copy(f, target / f.name)
    _write("/etc/initramfs-tools/conf.d/splash", "FRAMEBUFFER=y\n")
    runner.chroot(["plymouth-set-default-theme", "bashclub"])
    return True


ORANGE, BOLD, RESET = "\033[38;5;208m", "\033[1m", "\033[0m"
KEYONLY = "/usr/local/sbin/bashclub-ssh-keyonly"
MOK_ENROLL = "/usr/local/sbin/bashclub-mok-enroll"
WIFI_SETUP = "/usr/local/sbin/bashclub-wifi-setup"
# Treiber → Firmware-Paket (non-free-firmware) für bashclub-wifi-setup
WIFI_FIRMWARE = (("iwlwifi", "firmware-iwlwifi"), ("rtw88_*|rtw89_*|rtl8xxxu|rtl8188*|rtl8192*|rtl8723*|rtl8821*|rtl8822*|r8188eu", "firmware-realtek"),
                 ("ath9k*|ath10k*|ath11k*|ath12k*|carl9170", "firmware-atheros"),
                 ("brcmfmac*|brcmsmac", "firmware-brcm80211"), ("mt76*|mt79*", "firmware-mediatek"))
MOK_TARGET = "/usr/share/bashclub/mok.der"


def _table(rows, width):
    return "".join(f"   {ORANGE}{label:<{width}}{RESET}{text}\n" for label, text in rows)


def _box(title, lines):
    """Kasten in Orange, Breite nach dem längsten Text (lateinische Schrift)."""
    width = max(len(line) for line in lines) + 2
    top = f"── {title} " + "─" * (width - len(title) - 4)
    body = "".join(f"   {ORANGE}│{RESET} {line:<{width - 2}} {ORANGE}│{RESET}\n" for line in lines)
    return f"   {ORANGE}┌{top}┐{RESET}\n{body}   {ORANGE}└{'─' * width}┘{RESET}\n"


def motd(config):
    """Dateien der Begrüßung: /etc/motd leer (statt Debians Lizenztext), ein
    Skript mit Logo und den Hinweisen passend zu UEFI oder BIOS (zur Laufzeit
    erkannt) und der SSH-Kasten, der nur erscheint, solange sshd Passwörter
    annimmt. Texte in der Sprache der Installation; ANSI-Farben, lesbar auf
    hellem und dunklem Grund. Ergebnis: {Pfad: (Inhalt, Modus)}."""
    network = (_("Netzwerk"), "sudo nmtui")
    uefi = [network, (_("UEFI-Setup"), _("ZFSBootMenu: Esc, dann Strg+X → Reboot to UEFI Firmware")),
            (_("Speichertest"), _("ZFSBootMenu: Esc, dann Strg+X → Speichertest"))]
    bios = [network, (_("Speichertest"), _("beim Start Umschalt halten, dann memtest eintippen"))]
    width = max(len(label) for label, _text in uefi + bios) + 3
    logo = (f"\n   {ORANGE}╭───────╮{RESET}\n"
            f"   {ORANGE}│{RESET}  {ORANGE}>{RESET}_   {ORANGE}│{RESET}   {BOLD}Debian bashclub Edition{RESET} ({config['suite']})\n")
    welcome = ("#!/bin/sh\n# bashclub-install: Begrüßung, Hinweise passend zu UEFI oder BIOS\n"
               "if [ -d /sys/firmware/efi ]; then\n"
               "\tfw=UEFI\n"
               "\tsb=$(od -An -t u1 -j4 -N1 /sys/firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c"
               " 2>/dev/null | tr -d ' ')\n"
               "\t[ \"$sb\" = 1 ] && fw=\"UEFI · Secure Boot\"\n"
               "else\n\tfw=BIOS\nfi\n"
               f"cat <<'EOF'\n{logo}EOF\n"
               f"printf '   {ORANGE}╰───────╯{RESET}   %s · %s\\n\\n' {shlex.quote(_('Root auf ZFS mit ZFSBootMenu'))} \"$fw\"\n"
               f"if [ \"$fw\" = BIOS ]; then\n\tcat <<'EOF'\n{_table(bios, width)}EOF\n"
               f"else\n\tcat <<'EOF'\n{_table(uefi, width)}EOF\nfi\necho\n")
    box = _box("SSH", [_("Anmeldung per Passwort ist noch erlaubt."),
                       _("Nach ssh-copy-id abschalten:") + "  sudo bashclub-ssh-keyonly"])
    ssh = ("#!/bin/sh\n# bashclub-install: Hinweis, solange SSH Passwörter annimmt\n"
           "if sshd -T 2>/dev/null | grep -qi '^passwordauthentication yes'; then\n"
           f"\tcat <<'EOF'\n{box}\nEOF\nfi\n")
    mok_box = _box(_("Secure Boot"), [_("Der bashclub-Schlüssel ist nicht eingeschrieben. Wird Secure Boot"),
                                       _("eingeschaltet, startet das System nicht mehr:") + "  sudo bashclub-mok-enroll"])
    mok = ("#!/bin/sh\n# bashclub-install: Hinweis, solange der bashclub-Schlüssel (MOK) fehlt (nur UEFI)\n"
           f"if [ -d /sys/firmware/efi ] && [ -f {MOK_TARGET} ] && "
           f"mokutil --test-key {MOK_TARGET} 2>/dev/null | grep -q 'is not enrolled'; then\n"
           f"\tcat <<'EOF'\n{mok_box}\nEOF\nfi\n")
    wifi_box = _box(_("WLAN"), [_("WLAN-Karte erkannt, die Unterstützung fehlt:") + "  sudo bashclub-wifi-setup"])
    wifi = ("#!/bin/sh\n# bashclub-install: Hinweis, wenn WLAN-Hardware da ist, wpasupplicant aber fehlt\n"
            f"if ! dpkg -s wpasupplicant >/dev/null 2>&1 && {WIFI_SETUP} --detect >/dev/null 2>&1; then\n"
            f"\tcat <<'EOF'\n{wifi_box}\nEOF\nfi\n")
    return {"/etc/motd": ("", 0o644), "/etc/update-motd.d/20-bashclub": (welcome, 0o755),
            "/etc/update-motd.d/45-bashclub-wifi": (wifi, 0o755), WIFI_SETUP: (wifi_setup(), 0o755),
            "/etc/update-motd.d/50-bashclub-ssh": (ssh, 0o755), "/etc/update-motd.d/40-bashclub-mok": (mok, 0o755),
            KEYONLY: (keyonly(), 0o755), MOK_ENROLL: (mok_enroll(), 0o755)}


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
# Debian bashclub Edition: WLAN-Unterstützung nachinstallieren (bashclub-install)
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
# Debian bashclub Edition: bashclub-Schlüssel (MOK) einschreiben (bashclub-install)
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
# Debian bashclub Edition: Passwort-Anmeldung per SSH abschalten (bashclub-install)
set -eu
root=${{BASHCLUB_ROOT:-}}
conf=$root/etc/ssh/sshd_config.d/00-bashclub.conf
if [ -z "$root" ] && [ "$(id -u)" != 0 ]; then
	echo {q['root']} >&2
	exit 1
fi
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


def _setup_shell(runner):
    """Prompt und Farben in bashclub-Farben (hell/dunkel nach Terminal), bash-
    completion auch für root: /etc/bashclub/bashrc am Ende von ~/.bashrc (Vorlage
    für neue Benutzer und root). Vor dem Anlegen der Benutzer aufrufen."""
    _write("/etc/bashclub/bashrc", (SHARE / "shell" / "bashrc").read_text())
    line = "\n# Debian bashclub Edition: Prompt, Farben, Vervollständigung\n[ -r /etc/bashclub/bashrc ] && . /etc/bashclub/bashrc\n"
    for rc in ("etc/skel/.bashrc", "root/.bashrc"):
        path = Path(T, rc)
        text = path.read_text() if path.exists() else ""
        if "/etc/bashclub/bashrc" not in text:
            path.write_text(text + line)


def issue(config):
    """Anmeldebildschirm der Konsole (agetty): Namenszug, Rechner, Adressen.
    Ersetzt /etc/issue ganz (Diversion, siehe _write_motd), damit nicht
    zusätzlich Debians Zeile erscheint."""
    return (f"\\e{{bold}}  >_ Debian bashclub Edition ({config['suite']})\\e{{reset}}   \\n · \\l\n"
            "  IPv4: \\4   IPv6: \\6\n\n")


def _write_motd(config, runner):
    for path, (text, mode) in motd(config).items():
        _write(path, text, mode)
    if secureboot.MOK_CERT.is_file():
        _write(MOK_TARGET, secureboot.MOK_CERT.read_bytes())
    # /etc/issue gehört base-files: per Diversion beiseitelegen (Updates landen
    # in /etc/issue.debian, kein Nachfragen von dpkg), dann unsere Fassung.
    # Das Branding-Paket übernimmt die Diversion später (ADR 0010).
    runner.chroot(["dpkg-divert", "--local", "--rename", "--divert", "/etc/issue.debian", "--add", "/etc/issue"])
    _write("/etc/issue", issue(config))


def _write_first_boot(config):
    steps = config["hooks"]["first_boot"]
    if not steps:
        return
    _write("/usr/local/sbin/bashclub-first-boot", "#!/bin/sh\nset -e\n" + "\n".join(steps) + "\n", 0o755)
    _write("/etc/systemd/system/bashclub-first-boot.service",
           "[Unit]\nDescription=bashclub-install: einmalige Schritte nach dem ersten Start\n"
           "ConditionPathExists=/usr/local/sbin/bashclub-first-boot\nAfter=network-online.target\n"
           "Wants=network-online.target\n\n[Service]\nType=oneshot\n"
           "ExecStart=/usr/local/sbin/bashclub-first-boot\n"
           "ExecStartPost=/bin/rm -f /usr/local/sbin/bashclub-first-boot\n\n"
           "[Install]\nWantedBy=multi-user.target\n")
    Path(T, "etc/systemd/system/multi-user.target.wants").mkdir(parents=True, exist_ok=True)
    os.symlink("/etc/systemd/system/bashclub-first-boot.service",
               Path(T, "etc/systemd/system/multi-user.target.wants/bashclub-first-boot.service"))


def _bind_mounts(runner):
    mounts = []
    for source in ("/dev", "/dev/pts", "/proc", "/sys", "/run"):
        target = f"{T}{source}"
        Path(target).mkdir(parents=True, exist_ok=True)
        runner.run(["mount", "--rbind" if source in ("/dev", "/sys") else "--bind", source, target])
        mounts.append(target)
    return mounts


def _setup_esp(config, name, index, zbm, runner):
    part = f"{name}-part1"
    with tempfile.TemporaryDirectory() as esp:
        runner.run(["mount", part, esp])
        try:
            for directory in ("EFI/bashclub", "EFI/BOOT"):
                d = Path(esp, directory)
                d.mkdir(parents=True, exist_ok=True)
                # shim lädt grubx64.efi aus seinem Verzeichnis; das ist ZBM
                shutil.copy(f"{T}/usr/lib/shim/shimx64.efi.signed",
                            d / ("BOOTX64.EFI" if directory == "EFI/BOOT" else "shimx64.efi"))
                shutil.copy(f"{T}/usr/lib/shim/mmx64.efi.signed", d / "mmx64.efi")
                shutil.copy(zbm / "zfsbootmenu.EFI", d / "grubx64.efi")
            if (zbm / MEMTEST_EFI).is_file():
                # Speichertest wie auf der ISO: shim → Debians signiertes GRUB →
                # „linux“ lädt das (mit unserem Schlüssel signierte) memtest. shim
                # direkt auf memtest scheitert unter Secure Boot (gesehen 2026-10-24)
                d = Path(esp, "EFI/memtest")
                d.mkdir(parents=True, exist_ok=True)
                shutil.copy(f"{T}/usr/lib/shim/shimx64.efi.signed", d / "shimx64.efi")
                shutil.copy(f"{T}/usr/lib/shim/mmx64.efi.signed", d / "mmx64.efi")
                shutil.copy(f"{T}/usr/lib/grub/x86_64-efi-signed/grubx64.efi.signed", d / "grubx64.efi")
                Path(esp, "memtest").mkdir(exist_ok=True)
                shutil.copy(zbm / MEMTEST_EFI, Path(esp, "memtest", MEMTEST_EFI))
                # Debians GRUB sucht seine Konfiguration unter /EFI/debian, dann
                # neben der eigenen Datei: beide Orte, gleicher Inhalt
                for cfg in ("EFI/memtest/grub.cfg", "EFI/debian/grub.cfg"):
                    Path(esp, cfg).parent.mkdir(parents=True, exist_ok=True)
                    Path(esp, cfg).write_text(MEMTEST_GRUB)
            components = Path(esp, "zfsbootmenu")
            components.mkdir(exist_ok=True)
            for f in ("vmlinuz-bootmenu", "initramfs-bootmenu.img"):
                shutil.copy(zbm / f, components / f)
            if "bios" in config["firmware"]:
                syslinux = Path(esp, "syslinux")
                syslinux.mkdir(exist_ok=True)
                memtest = ""
                if (zbm / MEMTEST_BIOS).is_file():
                    Path(esp, "memtest").mkdir(exist_ok=True)
                    shutil.copy(zbm / MEMTEST_BIOS, Path(esp, "memtest", MEMTEST_BIOS))
                    memtest = f"\nLABEL memtest\n  LINUX /memtest/{MEMTEST_BIOS}\n"
                # PROMPT 0: Eingabeaufforderung nur mit gehaltener Umschalt- oder Alt-Taste
                (syslinux / "syslinux.cfg").write_text(
                    "# bashclub-install: ZFSBootMenu für BIOS; Umschalt halten und memtest\n"
                    "# eintippen startet den Speichertest\nDEFAULT zfsbootmenu\nPROMPT 0\nTIMEOUT 0\n\n"
                    "LABEL zfsbootmenu\n  KERNEL /zfsbootmenu/vmlinuz-bootmenu\n"
                    "  INITRD /zfsbootmenu/initramfs-bootmenu.img\n  APPEND ro quiet loglevel=0 zbm.timeout=3\n" + memtest)
        finally:
            runner.run(["umount", esp])
    if "bios" in config["firmware"]:
        runner.run(["chroot", T, "syslinux", "--install", "--directory", "/syslinux", os.path.realpath(part)])
        runner.run(["dd", "bs=440", "count=1", "conv=notrunc",
                    f"if={T}/usr/lib/syslinux/mbr/gptmbr.bin", f"of={os.path.realpath(name)}"])
