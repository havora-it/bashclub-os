"""Installation ausführen: Plan (Platten, Pools), Basissystem, Boot.

Pakete (bashclub-zfs-kernel, OpenZFS) und das ZFSBootMenu-Image kommen aus
lokalen Verzeichnissen, später aus apt.bashclub.org bzw. von der ISO.
Jede ESP des Boot-Pools bekommt dasselbe: shim + signiertes ZBM unter
EFI/bashclub und als Rückfall unter EFI/BOOT (startet ohne NVRAM-Eintrag),
für BIOS syslinux mit Kernel und initramfs von ZBM.
"""

import os
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path

from bashclub_install import plan, regions
from bashclub_install.i18n import _

T = plan.TARGET
PACKAGES = ("bashclub-zfs-kernel", "openzfs-zfs-modules-", "openzfs-zfsutils", "openzfs-zfs-zed",
            "openzfs-zfs-initramfs", "openzfs-libnvpair3", "openzfs-libuutil3", "openzfs-libzfs7",
            "openzfs-libzfsbootenv1", "openzfs-libzpool7")
EXTRA = ["openssh-server", "systemd-resolved", "shim-signed", "mokutil", "efibootmgr", "syslinux",
         "syslinux-common", "dosfstools", "gdisk", "locales", "console-setup", "keyboard-configuration"]
# Werkzeuge für den Betrieb (Wunschliste Thorsten, 2026-10-24); dnsutils heißt
# in trixie bind9-dnsutils, curl kommt schon mit debootstrap
TOOLS = ["vim", "htop", "net-tools", "bind9-dnsutils", "sudo", "gpg", "lsb-release", "wget",
         "apt-transport-https", "ssl-cert", "tmux", "jq"]
ZBM_FILES = ("zfsbootmenu.EFI", "vmlinuz-bootmenu", "initramfs-bootmenu.img")


BASHCLUB_KEYRING = "/usr/share/keyrings/bashclub-archive-keyring.gpg"
KEYRING_SOURCE = Path(__file__).resolve().parent.parent / "keys" / "bashclub-archive-keyring.gpg"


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


def sshd_config(config):
    """root nie per Passwort. Passwort-Anmeldung nur, solange es keinen
    Schlüssel gibt: Dann kommt man nach der Installation per SSH drauf und
    legt den Schlüssel nach (z. B. ssh-copy-id)."""
    keys = config["ssh_authorized_keys"] or any(u["ssh_authorized_keys"] for u in config["users"])
    password = "no" if keys else "yes"
    why = "Schlüssel vorhanden" if keys else "noch kein Schlüssel; nach ssh-copy-id auf no stellen"
    return (f"# bashclub-install: {why}\nPasswordAuthentication {password}\nKbdInteractiveAuthentication no\n"
            "PermitRootLogin prohibit-password\n")


def networkd(net):
    """systemd-networkd: die gewählte Karte (MAC), sonst alle Ethernet-Karten."""
    match = f"MACAddress={net['mac']}" if net.get("mac") else "Name=en*"
    lines = ["[Match]", match, "", "[Network]"]
    if net["dhcp"]:
        lines.append("DHCP=yes")
    else:
        lines.append(f"Address={net['address']}")
        if net.get("gateway"):
            lines.append(f"Gateway={net['gateway']}")
    lines += [f"DNS={d}" for d in net["dns"]]
    return "\n".join(lines) + "\n"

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

    out(_("Debian {suite} nach {target} (debootstrap)").format(suite=config["suite"], target=T))
    runner.run(["debootstrap", "--include=ca-certificates,curl", config["suite"], T, config["mirror"]])
    shutil.copy("/etc/hostid", f"{T}/etc/hostid")
    _write_system_files(config)
    # Für apt im chroot; systemd-resolved ersetzt die Datei beim Installieren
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
                       *microcode(Path("/proc/cpuinfo").read_text(), config["components"]), *firmware_packages])
        runner.chroot(["systemctl", "enable", "systemd-networkd", "systemd-resolved", "ssh"])
        runner.chroot(["locale-gen"])
        out(_("Benutzer anlegen"))
        _create_users(config, runner)
        runner.run(["zfs", "set", "org.zfsbootmenu:commandline=quiet", f"{boot['name']}/ROOT"])
        for step in config["hooks"]["post_install"]:
            runner.chroot(["sh", "-c", step])
        _write_first_boot(config)
        out(_("Bootfähig machen: jede ESP des Boot-Pools"))
        for index, name in enumerate(boot["disks"], 1):
            _setup_esp(config, name, index, zbm, runner)
        if Path("/sys/firmware/efi").is_dir() and "uefi" in config["firmware"]:
            # Im chroot: dort ist efibootmgr installiert, /sys mit den
            # EFI-Variablen eingebunden. Rückwärts, efibootmgr stellt den
            # neuesten Eintrag nach vorn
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
        _write(BASHCLUB_KEYRING, KEYRING_SOURCE.read_bytes())
    _write("/etc/systemd/network/50-bashclub.network", networkd(config["network"]))
    if config["ssh_authorized_keys"]:
        _write("/root/.ssh/authorized_keys", "\n".join(config["ssh_authorized_keys"]) + "\n", 0o600)
        os.chmod(Path(T, "root/.ssh"), 0o700)
    _write("/etc/ssh/sshd_config.d/00-bashclub.conf", sshd_config(config))
    _write("/etc/default/locale", f"LANG={config['locale']}\n")
    layout, variant = regions.split_keyboard(config["keyboard"])
    _write("/etc/default/keyboard", f'XKBMODEL="pc105"\nXKBLAYOUT="{layout}"\nXKBVARIANT="{variant}"\n'
           'XKBOPTIONS=""\nBACKSPACE="guess"\n')
    # Schrift mit allen lateinischen Sonderzeichen (ą, ł, ő, č …) auf der Konsole
    _write("/etc/default/console-setup", 'ACTIVE_CONSOLES="/dev/tty[1-6]"\nCHARMAP="UTF-8"\nCODESET="Uni2"\n'
           'FONTFACE="Terminus"\nFONTSIZE="8x16"\n')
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
            components = Path(esp, "zfsbootmenu")
            components.mkdir(exist_ok=True)
            for f in ("vmlinuz-bootmenu", "initramfs-bootmenu.img"):
                shutil.copy(zbm / f, components / f)
            if "bios" in config["firmware"]:
                syslinux = Path(esp, "syslinux")
                syslinux.mkdir(exist_ok=True)
                (syslinux / "syslinux.cfg").write_text(
                    "# bashclub-install: ZFSBootMenu für BIOS\nDEFAULT zfsbootmenu\nTIMEOUT 0\n\n"
                    "LABEL zfsbootmenu\n  KERNEL /zfsbootmenu/vmlinuz-bootmenu\n"
                    "  INITRD /zfsbootmenu/initramfs-bootmenu.img\n  APPEND ro quiet loglevel=0\n")
        finally:
            runner.run(["umount", esp])
    if "bios" in config["firmware"]:
        runner.run(["chroot", T, "syslinux", "--install", "--directory", "/syslinux", os.path.realpath(part)])
        runner.run(["dd", "bs=440", "count=1", "conv=notrunc",
                    f"if={T}/usr/lib/syslinux/mbr/gptmbr.bin", f"of={os.path.realpath(name)}"])
