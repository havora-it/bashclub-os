"""Installation ausführen: Plan (Platten, Pools), Basissystem, Boot.

Unsere Pakete (Kernel mit OpenZFS, bashclub-zfsbootmenu, bashclub-base,
bashclub-branding-default, bashclub-archive-keyring) kommen aus einem lokalen
Verzeichnis (auf der ISO) und danach per apt aus apt.bashclub.org: Was von uns
ins System kommt, schreibt der Installer nicht selbst, sondern installiert es
als Paket (ADR 0010), damit apt es aktuell hält. Der Installer schreibt nur,
was zu dieser Installation gehört (Netz, Benutzer, Sprache, Paketquellen).
Die ESPs richtet bashclub-zbm-update aus bashclub-zfsbootmenu ein.
"""

import base64
import os
import secrets
import shlex
import shutil
import subprocess
import urllib.request
from pathlib import Path

from bashclub_install import clock, config as config_mod, console, network, plan, product, regions, secureboot
from bashclub_install.disks import partition
from bashclub_install.i18n import _
from bashclub_install.system import BOOT_CMDLINE, QUIET_BOOT_VERSION, WIFI_PACKAGES

T = plan.TARGET
# Metapaket der Kernel-Linie (config kernel_line); steht in PACKAGES vorn
KERNEL_PACKAGES = {"stable": "bashclub-zfs-kernel", "current": "bashclub-zfs-kernel-backports"}
PACKAGES = ("bashclub-zfs-kernel", "openzfs-zfs-modules-", "openzfs-zfsutils", "openzfs-zfs-zed",
            "openzfs-zfs-initramfs", "openzfs-libnvpair3", "openzfs-libuutil3", "openzfs-libzfs7",
            "openzfs-libzfsbootenv1", "openzfs-libzpool7",
            product.ZBM_PACKAGE,  # bashclub-zfsbootmenu oder das einer anderen Marke
            "bashclub-base", "bashclub-branding-default", "bashclub-archive-keyring", "bashclub-boot-env",
            "bashclub-updates",
            product.BASE_SLUG)  # Metapaket: hält die Liste nach Updates vollständig
# plymouth: sein initramfs-Hook braucht fontconfig (fonts.conf, fc-match,
# fc-cache) und eine Schrift, ohne Empfehlungen nicht dabei; zstd für das initramfs;
# apparmor wie bei Debian (kommt dort über die Empfehlung des Kernels)
EXTRA = ["openssh-server", "apparmor", "network-manager", "plymouth", "systemd-timesyncd", "util-linux-extra", "fontconfig", "fonts-dejavu-core", "zstd", "shim-signed",
         # signiertes GRUB nur als Lader für den Speichertest (kein Bootloader)
         "grub-efi-amd64-signed", "mokutil", "efibootmgr", "syslinux",
         "syslinux-common", "dosfstools", "gdisk", "locales", "console-setup", "keyboard-configuration"]
# Werkzeuge für den Betrieb (Wunschliste Thorsten, 2026-10-24); dnsutils heißt
# in trixie bind9-dnsutils, curl kommt schon mit debootstrap
TOOLS = ["bash-completion", "vim", "htop", "net-tools", "bind9-dnsutils", "sudo", "gpg", "lsb-release", "wget",
         "apt-transport-https", "ssl-cert", "tmux", "jq"]


BASHCLUB_KEYRING = "/usr/share/keyrings/bashclub-archive-keyring.gpg"
# Werkseinstellung: Snapshot des Root-BE am Ende, mit Hold (bashclub-be factory-reset)
FACTORY_SNAPSHOT = "werkseinstellung"
FACTORY_HOLD = "bashclub-werkseinstellung"
SHARE = Path(__file__).resolve().parent.parent
# Pakete eines abgeleiteten Produkts von der ISO (ISO-Bau: EXTRA_DEBS); der
# Installer installiert sie nach den eigenen, mit EXTRA_PACKAGES aus product.env
EXTRA_DIR = SHARE / "extra-packages"
KEYRING_SOURCE = SHARE / "keys" / "bashclub-archive-keyring.gpg"
# Schlüssel des bashclub-Repos direkt vom Server (aktuell, auch nach einem
# Schlüsselwechsel); ohne Netz der Schlüssel von der ISO
KEYRING_URL = "https://apt.bashclub.org/gpg/bashclub.pub"
SPL_HOSTID = Path("/sys/module/spl/parameters/spl_hostid")
# Linie current während der Installation: Kernel und Firmware aus Backports wie
# mit dem Pin aus bashclub-zfs-kernel-backports (der liegt erst nach dem
# Entpacken da). Danach entfernt, es gilt der des Pakets
INSTALL_PIN = "/etc/apt/preferences.d/bashclub-install-backports"


def backports_pin(suite):
    return ("# bashclub-install: nur während der Installation (Linie current), dann gilt\n"
            "# der Pin aus bashclub-zfs-kernel-backports\n"
            f"Package: linux-* firmware-*\nPin: release n={suite}-backports\nPin-Priority: 500\n")


def sources(config):
    """Paketquellen (deb822) des Zielsystems: Dateiname → Inhalt."""
    suite, mirror = config["suite"], config["mirror"]
    components = " ".join(config["components"])
    security = mirror.replace("/debian", "/debian-security") if mirror.endswith("/debian") else \
        "https://security.debian.org/debian-security"
    # Linie current: <suite>-backports dazu; welche Pakete daraus kommen
    # (nur linux-* und firmware-*), regelt der Pin aus bashclub-zfs-kernel-backports
    backports = f" {suite}-backports" if config.get("kernel_line") == "current" else ""
    result = {"debian.sources":
              f"Types: deb\nURIs: {mirror}\nSuites: {suite} {suite}-updates{backports}\nComponents: {components}\n"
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


def calendar(time):
    """hourly oder HH:MM (täglich) als systemd OnCalendar."""
    return "hourly" if time == "hourly" else f"*-*-* {time}:00"


def updates_conf(config):
    """/etc/bashclub/updates.conf aus der Antwortdatei (bashclub-updates)."""
    updates = config["updates"]
    return ("# bashclub-updates: automatische Updates und Neustart (vom Installer aus der\n"
            "# Antwortdatei). Nach Änderungen: bashclub-updates apply\n"
            "# AUTO: yes/no – Updates automatisch installieren (unattended-upgrades)\n"
            f"AUTO={'yes' if updates['auto'] else 'no'}\n"
            "# UPDATE_CALENDAR: wann Paketlisten geholt und Updates installiert werden (systemd OnCalendar)\n"
            f'UPDATE_CALENDAR="{calendar(updates["time"])}"\n'
            "# REBOOT: window (zu REBOOT_CALENDAR), asap (sobald nötig), never (nur melden);\n"
            "# neu gestartet wird nur, wenn es nötig ist, immer über bashclub-be (Probe-Boot)\n"
            f"REBOOT={updates['reboot']}\n"
            f'REBOOT_CALENDAR="*-*-* {updates["reboot_time"]}:00"\n')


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

# Gastwerkzeuge des Hypervisors: qemu-guest-agent zieht das Metapaket immer
# (die Unit startet nur, wenn der Kanal org.qemu.guest_agent.0 da ist, und
# kommt so auch per Update auf bestehende Systeme); die übrigen sind größer und
# nur in ihrer Umgebung sinnvoll, deshalb nur bei der Installation dort
GUEST_TOOLS = {"vmware": ["open-vm-tools"], "microsoft": ["hyperv-daemons"]}


def guest_tools(run=subprocess.run):
    """Gastwerkzeuge für den Hypervisor, auf dem das Live-System läuft (systemd-detect-virt)."""
    try:
        result = run(["systemd-detect-virt", "--vm"], capture_output=True, text=True)
    except FileNotFoundError:
        return []
    return GUEST_TOOLS.get(result.stdout.strip(), [])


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
            # Ohne Eingabe: Eine Rückfrage (z. B. von dpkg) endet sofort statt ewig zu warten
            result = subprocess.run(argv, input=input, text=True, stdout=self.log, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL if input is None else None,
                                    env={**os.environ, "DEBIAN_FRONTEND": "noninteractive", "LC_ALL": "C.UTF-8",
                                         # postinst unserer Pakete: ESPs, initramfs macht der Installer
                                         "BASHCLUB_INSTALL": "1"})
        except FileNotFoundError as e:
            raise InstallError(f"Programm fehlt: {argv[0]}") from e
        if result.returncode != 0:
            raise InstallError(f"{shlex.join(argv)} scheiterte ({result.returncode}), siehe {self.log.name}")

    def chroot(self, argv, input=None):
        self.run(["chroot", T, *argv], input=input)


def new_hostid(runner, randbits=secrets.randbits, sysfs=SPL_HOSTID):
    """Zufällige Hostid für diese Installation, im Live-System gesetzt (die
    Pools tragen sie im Label) und später nach /etc/hostid des Systems kopiert.
    Die ISO bringt eine feste Hostid mit (beim Bau entstanden); übernommen,
    hätte jede Installation dieselbe, und ein fremder Pool desselben Namens
    (Sicherung, Platte eines anderen Servers) ließe sich ohne -f importieren.
    Zurück: die Hostid."""
    hostid = 0
    while hostid in (0, 0xFFFFFFFF):
        hostid = randbits(32)
    runner.run(["zgenhostid", "-f", f"{hostid:08x}"])
    # Ein gesetzter Modulparameter hätte Vorrang vor /etc/hostid
    try:
        sysfs.write_text(f"{hostid}\n")
    except OSError:
        pass                        # Modul noch nicht geladen: liest dann /etc/hostid
    return hostid


def install(config, disks, packages_dir, runner, out=print, extra_dir=None):
    line = config.get("kernel_line", "stable")
    packages = _package_files(Path(packages_dir), line)
    extra = sorted(Path(extra_dir or EXTRA_DIR).glob("*.deb"))
    boot = next(p for p in config["pools"] if p["boot"])

    out(_("Eigene Hostid für diese Installation"))
    new_hostid(runner)
    for step in config["hooks"]["pre_partition"]:
        runner.run(["sh", "-c", step])
    for step in plan.build(config, disks):
        if step.text:
            out(step.text)
        if step.argv:
            runner.run(step.argv)

    # Pflicht: bashclub-Schlüssel unter UEFI mit shim immer vormerken (der
    # Assistent erledigt das vorher; hier für die unbeaufsichtigte Installation)
    # Im Assistenten bei Secure Boot aus abgelehnt oder gescheitert: nicht erneut
    if not secureboot.skipped and secureboot.EFI.is_dir() and secureboot.MOKLIST.exists() \
            and secureboot.MOK_CERT.is_file() and not secureboot.enrolled(subprocess.run, secureboot.MOK_CERT):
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
        if line == "current":
            out(_("Kernel-Linie aktuell: Kernel und Firmware aus {suite}-backports").format(suite=config["suite"]))
            _write(INSTALL_PIN, backports_pin(config["suite"]))
        runner.chroot(["apt-get", "update", "-qq"])
        # Plymouth vor dem Branding (Depends); geänderte Konfigurationsdateien ohne
        # Rückfrage: Standard, sonst die vorhandene Fassung (gesehen 2026-10-25:
        # plymouthd.conf, die Installation wartete auf eine Antwort)
        runner.chroot(["apt-get", "install", "-y", "-q", "--no-install-recommends",
                       "-o", "Dpkg::Options::=--force-confdef", "-o", "Dpkg::Options::=--force-confold",
                       *[f"/var/cache/bashclub-install/{f.name}" for f in packages], *EXTRA, *TOOLS,
                       *microcode(Path("/proc/cpuinfo").read_text(), config["components"]), *firmware_packages,
                       *wifi_packages(config), *guest_tools(),
                       # NetworkManager allein; ifupdown aus debootstrap würde Karten mitverwalten
                       "ifupdown-"])
        Path(T, INSTALL_PIN.lstrip("/")).unlink(missing_ok=True)
        _install_extra(extra, cache, runner, out, config_mod.debconf()[0])
        runner.chroot(["systemctl", "enable", "NetworkManager", "ssh"])
        runner.chroot(["locale-gen"])
        out(_("Benutzer anlegen"))
        _create_users(config, runner)
        _write("/etc/motd", "")
        # Ruhiger Start: Plymouth-Theme aus dem Branding-Paket, keine Meldungen
        # außer Fehlern; Marke, damit bashclub-base nichts mehr ergänzt
        runner.run(["zfs", "set", f"org.zfsbootmenu:commandline={BOOT_CMDLINE}",
                    f"org.bashclub:quiet-boot={QUIET_BOOT_VERSION}", f"{boot['name']}/ROOT"])
        for step in config["hooks"]["post_install"]:
            runner.chroot(["sh", "-c", step])
        _write_first_boot(config)
        out(_("Bootfähig machen: jede ESP des Boot-Pools"))
        _setup_boot(config, boot, runner)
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

    # Werkseinstellung (bashclub-os#31): Stand direkt nach der Installation,
    # dauerhaft; zfs hold schützt ihn vor jeder Aufräumregel (bashclub-be
    # prune, Probe-Boot, zfs destroy -r), bashclub-be factory-reset startet daraus
    factory = f"{boot['name']}/ROOT/debian@{FACTORY_SNAPSHOT}"
    out(_("Werkseinstellung sichern: {snapshot}").format(snapshot=factory))
    runner.run(["zfs", "snapshot", "-o", "org.bashclub:be=factory", factory])
    runner.run(["zfs", "hold", FACTORY_HOLD, factory])

    out(_("Pools exportieren"))
    runner.run(["zfs", "umount", "-a"])
    for pool in reversed(config["pools"]):
        runner.run(["zpool", "export", pool["name"]])
    out(_("Fertig. Nach dem Neustart startet ZFSBootMenu das System."))


def _install_extra(files, cache, runner, out, selections=""):
    """Zusatzpakete eines abgeleiteten Produkts (von der ISO und EXTRA_PACKAGES)
    nach den eigenen: Sie dürfen bashclub-Pakete ersetzen (z. B. das Branding).
    Vorher die Vorbelegungen für debconf (defaults.d/*.debconf), damit die
    Maintainer-Skripte sie schon bei der ersten Installation sehen."""
    names = product.EXTRA_PACKAGES
    if not files and not names:
        return
    if selections:
        out(_("debconf-Vorbelegungen: {count}").format(count=selections.count("\n")))
        runner.chroot(["debconf-set-selections"], input=selections)
    out(_("Zusatzpakete: {packages}").format(packages=", ".join([f.name.split("_")[0] for f in files] + names)))
    for f in files:
        shutil.copy(f, cache)
    runner.chroot(["apt-get", "install", "-y", "-q", "--no-install-recommends",
                   "-o", "Dpkg::Options::=--force-confdef", "-o", "Dpkg::Options::=--force-confold",
                   *[f"/var/cache/bashclub-install/{f.name}" for f in files], *names])


def _package_files(directory, line="stable"):
    """Unsere Pakete von der ISO; Metapaket und ZFS-Module der Kernel-Linie."""
    files = sorted(directory.glob("*.deb"))
    chosen = []
    for prefix in (KERNEL_PACKAGES[line], *PACKAGES[1:]):
        match = [f for f in files if f.name.startswith(prefix + ("_" if not prefix.endswith("-") else ""))]
        if not match:
            raise InstallError(f"{directory}: kein Paket {prefix}*.deb"
                               + (_(" (Kernel-Linie aktuell gibt es auf dieser ISO nicht)") if prefix == KERNEL_PACKAGES["current"] else ""))
        if prefix == "openzfs-zfs-modules-" and len(match) > 1:
            # Module beider Linien auf der ISO: die, von denen das Metapaket abhängt
            match = [f for f in match if f.name.split("_")[0] in _depends(chosen[0])] or match
        chosen.append(match[-1])
    return chosen


def _depends(deb):
    """Paketnamen aus Depends eines .deb (leer, wenn es sich nicht lesen lässt)."""
    result = subprocess.run(["dpkg-deb", "-f", str(deb), "Depends"], capture_output=True, text=True)
    if result.returncode:
        return set()
    return {d.strip().split()[0] for d in result.stdout.replace("|", ",").split(",") if d.strip()}


def kernel_lines(directory):
    """Kernel-Linien, deren Metapaket auf der ISO liegt (stable immer zuerst)."""
    return tuple(line for line, package in KERNEL_PACKAGES.items()
                 if line == "stable" or any(Path(directory).glob(f"{package}_*.deb")))


def _write(path, text, mode=0o644):
    path = Path(T, path.lstrip("/"))
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, bytes):
        path.write_bytes(text)
    else:
        path.write_text(text)
    os.chmod(path, mode)


def hosts(config):
    """/etc/hosts wie beim Debian-Installer: mit Domain der FQDN zuerst, damit
    hostname -f ihn liefert; /etc/hostname bleibt der Kurzname."""
    host = config["hostname"]
    names = f"{host}.{config['domain']} {host}" if config.get("domain") else host
    return f"127.0.0.1 localhost\n127.0.1.1 {names}\n::1 localhost ip6-localhost ip6-loopback\n"


def _write_system_files(config):
    host = config["hostname"]
    _write("/etc/hostname", host + "\n")
    _write("/etc/hosts", hosts(config))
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
    # Vor dem Paket: dpkg behält die vorhandene Datei (--force-confold), das
    # postinst von bashclub-updates übernimmt sie
    _write("/etc/bashclub/updates.conf", updates_conf(config))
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


def _setup_boot(config, boot, runner):
    """Jede ESP des Boot-Pools: bashclub-zbm-update (Paket bashclub-zfsbootmenu)
    legt shim, ZFSBootMenu, Speichertest und für BIOS syslinux.cfg ab und die
    UEFI-Einträge „bashclub <n>“ vorn in der Bootreihenfolge an – derselbe Weg
    wie bei jedem späteren Update. Für BIOS danach syslinux in die ESP und den
    GPT-MBR auf jede Platte."""
    bios = "bios" in config["firmware"]
    efi = Path("/sys/firmware/efi").is_dir() and "uefi" in config["firmware"]
    esps = [os.path.realpath(partition(name, 1)) for name in boot["disks"]]
    runner.chroot(["bashclub-zbm-update", "--install", *(["--bios"] if bios else []),
                   *([] if efi else ["--no-efi-entries"]), *esps])
    if bios:
        for name, esp in zip(boot["disks"], esps):
            runner.run(["chroot", T, "syslinux", "--install", "--directory", "/syslinux", esp])
            runner.run(["dd", "bs=440", "count=1", "conv=notrunc",
                        f"if={T}/usr/lib/syslinux/mbr/gptmbr.bin", f"of={os.path.realpath(name)}"])
