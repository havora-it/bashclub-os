"""Wiederherstellung (Recovery) von der ISO: Menüeintrag „Wiederherstellung“
im Bootmenü, ohne Rescue-System des Providers.

Ein geführtes Menü (whiptail, dieselbe Oberfläche wie der Assistent) und
dieselben Schritte als Befehle ohne Rückfrage (für SSH und Tests):

    bashclub-recovery                      Menü
    bashclub-recovery status               Pools, Boot Environments, Schlüssel, SSH
    bashclub-recovery import [--readonly] [--force] [--no-mount] [--be BE] POOL|GUID
    bashclub-recovery unlock [--recovery-key | --clevis JWE] DATASET   (Schlüssel auf stdin)
    bashclub-recovery be list|activate|clone|rollback …
    bashclub-recovery boot [--no-bios] [--no-efi] [--format --yes]
    bashclub-recovery scrub POOL
    bashclub-recovery diagnose [--to VERZEICHNIS]
    bashclub-recovery ssh on [--key-url URL] [--key SCHLÜSSEL] [--password] | off
    bashclub-recovery export | reboot | poweroff

Grundsätze: Nichts wird ohne ausdrückliche Bestätigung geändert; ein Pool
wird nur auf Wunsch importiert (das Live-System importiert nichts selbst),
immer mit altroot /mnt und ohne automatisches Einhängen. Zurückrollen geht
standardmäßig als neues Boot Environment (Klon), zfs rollback nur nach
Abtippen. Schlüssel werden nie als Argument übergeben, nie protokolliert und
nie auf eine Platte geschrieben.
"""

import argparse
import hashlib
import os
import re
import secrets
import shlex
import string
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from bashclub_install import i18n, product, regions, wizard
from bashclub_install.i18n import _

ALTROOT = "/mnt"
STATE = Path("/run/bashclub-recovery")
ESP_TYPE = "c12a7328-f81f-11d2-ba4b-00a0c93ec93b"
# Zustand des Probe-Boots auf den ESPs (bashclub-be, bashclub-zfsbootmenu)
PROBE_FILE = "bashclub/probe"
# Ergänzungen eines abgeleiteten Produkts (ISO-Bau: RECOVERY_D)
EXTENSIONS = Path("/usr/share/bashclub-install/recovery.d")
SSHD_DROPIN = Path("/etc/ssh/sshd_config.d/10-bashclub-recovery.conf")
SUDOERS = Path("/etc/sudoers.d/bashclub-recovery")
AUTHORIZED_KEYS = Path("/root/.ssh/authorized_keys")
RECOVERY_USER = "recovery"
# Einmal-Passwort: ohne leicht verwechselbare Zeichen (0/o, 1/l/i)
PASSWORD_ALPHABET = "".join(c for c in string.ascii_lowercase + string.digits if c not in "0o1li")
# Wiederherstellungsschlüssel (Ausdruck, ADR 0025 in freehold-docs): 4 Zeilen
# zu 16 Hex-Zeichen, je Zeile 2 Prüfzeichen
KEY_LINES, LINE_HEX, CHECK_HEX = 4, 16, 2
REBOOT, POWEROFF = 11, 12
OK, FAILED, USAGE = 0, 1, 2


class RecoveryError(Exception):
    pass


# --- Befehle ------------------------------------------------------------------

class System:
    """Führt Befehle aus; in Tests ersetzt. Ausgaben in LC_ALL=C (zum Lesen),
    Eingaben (Schlüssel) nur über stdin, nie im Protokoll."""

    def __init__(self, log="/var/log/bashclub-recovery.log"):
        self.log = log

    def _note(self, argv, code):
        try:
            with open(self.log, "a") as f:
                f.write(f"{time.strftime('%F %T')} [{code}] {shlex.join(argv)}\n")
        except OSError:
            pass

    def call(self, argv, input=None):
        """(Rückgabe, stdout, stderr)"""
        try:
            # errors=replace: Journal und zpool history enthalten auch Bytes, die
            # kein UTF-8 sind (im VM-Test brach die Diagnose daran ab)
            result = subprocess.run(argv, input=input, capture_output=True, text=True, encoding="utf-8",
                                    errors="replace", env={**os.environ, "LC_ALL": "C.UTF-8"})
        except FileNotFoundError:
            self._note(argv, "fehlt")
            return 127, "", _("Programm fehlt: {name}").format(name=argv[0])
        self._note(argv, result.returncode)
        return result.returncode, result.stdout, result.stderr

    def capture(self, argv, input=None, check=True):
        code, out, err = self.call(argv, input)
        if check and code != 0:
            raise RecoveryError(f"{shlex.join(argv)}: {err.strip() or code}")
        return out

    def ok(self, argv):
        return self.call(argv)[0] == 0

    def interactive(self, argv, env=None):
        """Am Terminal (Shell, chroot, nmtui, scp mit Passwortabfrage)."""
        self._note(argv, "interaktiv")
        try:
            return subprocess.run(argv, env={**os.environ, **(env or {})}).returncode
        except FileNotFoundError:
            return 127


# --- Pools ----------------------------------------------------------------------

@dataclass
class Pool:
    name: str
    health: str
    readonly: bool


def importable(system):
    """Pools, die sich importieren lassen: [{name, id, state, status}]."""
    pools, current = [], None
    for line in system.capture(["zpool", "import"], check=False).splitlines():
        key, sep, value = line.strip().partition(":")
        if not sep:
            continue
        key, value = key.strip(), value.strip()
        if key == "pool":
            current = {"name": value, "id": "", "state": "", "status": ""}
            pools.append(current)
        elif current is not None and key in ("id", "state", "status") and not current[key]:
            current[key] = value
    return pools


def imported(system):
    result = []
    for line in system.capture(["zpool", "list", "-H", "-o", "name,health"], check=False).splitlines():
        name, _sep, health = line.partition("\t")
        if name:
            readonly = system.capture(["zpool", "get", "-H", "-o", "value", "readonly", name], check=False).strip()
            result.append(Pool(name, health, readonly == "on"))
    return result


def block_devices(system, columns, device=None):
    """lsblk -P (Schlüssel="Wert", auch bei leeren Spalten eindeutig) → [dict]."""
    out = system.capture(["lsblk", "-Pnpo", columns, *([device] if device else [])], check=False)
    return [dict(re.findall(r'([A-Z:-]+)="([^"]*)"', line)) for line in out.splitlines() if line.strip()]


def is_guid(pool):
    """Pool-Namen beginnen mit einem Buchstaben; nur Ziffern ist eine GUID."""
    return pool.isdigit()


def pool_devices(system):
    """Geräte mit ZFS-Label: [{device, name, guid, hostid, hostname}] (zdb -l)."""
    # Kandidaten: lsblk (udev) und blkid (liest selbst); im Live-System fehlte
    # bei lsblk das Label (VM-Test Lauf 3), deshalb zählt das Label von zdb
    devices = [d["NAME"] for d in block_devices(system, "NAME,FSTYPE") if d.get("FSTYPE") == "zfs_member"]
    devices += system.capture(["blkid", "-o", "device", "-t", "TYPE=zfs_member"], check=False).split()
    result = []
    for dev in dict.fromkeys(devices):
        label = system.capture(["zdb", "-l", dev], check=False)
        name = re.search(r"^\s*name:\s*'([^']*)'\s*$", label, re.M)
        if not name:
            continue
        fields = {key: re.search(rf"^\s*{key}:\s*(\d+)\s*$", label, re.M) for key in ("pool_guid", "hostid")}
        host = re.search(r"^\s*hostname:\s*'([^']*)'\s*$", label, re.M)
        result.append({"device": dev, "name": name.group(1),
                       "guid": fields["pool_guid"].group(1) if fields["pool_guid"] else "",
                       "hostid": int(fields["hostid"].group(1)) if fields["hostid"] else None,
                       "hostname": host.group(1) if host else ""})
    return result


def pool_hostid(system, pool):
    """Hostid, mit der der Pool (Name oder GUID) zuletzt benutzt wurde (zdb -l
    einer Partition), oder None. Übernimmt das Live-System sie, ist kein -f
    nötig, und das installierte System importiert den Pool danach wie gewohnt."""
    key = "guid" if is_guid(pool) else "name"
    for dev in pool_devices(system):
        if dev[key] == pool and dev["hostid"]:
            return dev["hostid"]
    return None


def pool_name(system, pool):
    """Name eines importierten Pools, auch wenn er per GUID angegeben ist."""
    if not is_guid(pool):
        return pool
    for line in system.capture(["zpool", "list", "-H", "-o", "name,guid"], check=False).splitlines():
        name, _sep, guid = line.partition("\t")
        if guid.strip() == pool:
            return name
    raise RecoveryError(_("Pool {pool} ist nicht importiert").format(pool=pool))


def adopt_hostid(system, hostid, sysfs=Path("/sys/module/spl/parameters/spl_hostid")):
    system.capture(["zgenhostid", "-f", f"{hostid:08x}"])
    try:
        sysfs.write_text(f"{hostid}\n")
    except OSError:
        pass                        # ältere spl lesen /etc/hostid beim Import


def private_altroot(system, altroot=ALTROOT):
    """altroot als eigenes, privates Dateisystem: Mounts des Pools darunter
    gelangen nicht in die Mount-Namensräume von Diensten (systemd-udevd,
    logind, NetworkManager …). Sonst hielten deren Kopien den Pool fest, und
    zpool export meldete „pool is busy“ (VM-Test Lauf 5)."""
    if not system.ok(["mountpoint", "-q", altroot]):
        Path(altroot).mkdir(parents=True, exist_ok=True)
        system.capture(["mount", "-t", "tmpfs", "-o", "mode=0755,size=1m", "bashclub-recovery", altroot])
    system.capture(["mount", "--make-private", altroot])


def import_pool(system, pool, readonly=False, force=False, altroot=ALTROOT):
    """Pool per Name oder GUID importieren (GUID: wenn mehrere Pools denselben
    Namen tragen, z. B. „rpool“ des Servers und einer Sicherung). Zurück: Name."""
    private_altroot(system, altroot)
    hostid = pool_hostid(system, pool)
    if hostid:
        adopt_hostid(system, hostid)
    system.hostid = hostid
    argv = ["zpool", "import", "-N", "-R", altroot, *(["-o", "readonly=on"] if readonly else []),
            *(["-f"] if force else []), pool]
    code, _out, err = system.call(argv)
    if code != 0:
        raise RecoveryError(err.strip() or f"zpool import {pool}: {code}")
    return pool_name(system, pool)


def pool_choices(system, found):
    """Auswahl für den Import: [(Schlüssel, Text)]. Schlüssel ist der Name,
    tragen mehrere Pools denselben Namen, die GUID. Der Text nennt GUID,
    Geräte mit Größe und den Rechner, der den Pool zuletzt benutzte."""
    devices = pool_devices(system)
    sizes = {d.get("NAME"): d.get("SIZE", "") for d in block_devices(system, "NAME,SIZE")}
    names = [p["name"] for p in found]
    choices = []
    for p in found:
        mine = [d for d in devices if d["guid"] == p["id"]]
        text = f"{p['name']}  ({p['state']})  GUID {p['id']}"
        if mine and mine[0]["hostname"]:
            text += "  " + _("zuletzt: {host}").format(host=mine[0]["hostname"])
        if mine:
            text += "  " + ", ".join(f"{d['device']} {sizes.get(d['device'], '')}".strip() for d in mine)
        choices.append((p["id"] if names.count(p["name"]) > 1 and p["id"] else p["name"], text))
    return choices


def needs_force(message):
    """Meldung von zpool import: Pool scheint von einem anderen System benutzt."""
    return any(text in message for text in ("in use from another system", "may be in use", "zpool import -f",
                                            "last accessed by another"))


def bootfs(system, pool):
    value = system.capture(["zpool", "get", "-H", "-o", "value", "bootfs", pool], check=False).strip()
    return None if value in ("", "-") else value


def mounted_root(system, altroot=ALTROOT):
    """Dataset, das unter altroot hängt (das eingehängte Boot Environment)."""
    # Unter dem BE liegt das private tmpfs (private_altroot): oberstes ZFS zählt
    found = None
    for line in system.capture(["findmnt", "-n", "-o", "SOURCE,FSTYPE", altroot], check=False).splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1] == "zfs":
            found = parts[0]
    return found


def mount_system(system, pool, be=None, altroot=ALTROOT):
    """Boot Environment (Standard: bootfs) unter altroot einhängen, dann alles
    Übrige mit canmount=on (/home, /var/log …); gesperrte Daten bleiben aus."""
    be = be or bootfs(system, pool)
    if not be:
        raise RecoveryError(_("Pool {pool} hat kein bootfs (kein Boot-Pool?)").format(pool=pool))
    current = mounted_root(system, altroot)
    if current and current != be:
        raise RecoveryError(_("Unter {path} hängt schon {be}").format(path=altroot, be=current))
    if not current:
        system.capture(["zfs", "mount", be])
    system.call(["zfs", "mount", "-a"])
    return be


def export_pools(system, force=False):
    """Alle importierten Pools exportieren; [(Pool, Fehler)] für die gescheiterten."""
    unbind(system)
    failed = []
    for pool in imported(system):
        argv = ["zpool", "export", *(["-f"] if force else []), pool.name]
        code, _out, err = system.call(argv)
        if code != 0 and system.ok(["mountpoint", "-q", ALTROOT]):
            # Reste unter altroot (Bind-Mounts, Untermounts) zuerst aushängen
            system.call(["umount", "--recursive", ALTROOT])
            code, _out, err = system.call(argv)
        if code != 0:
            # Was den Pool noch hält: eingehängte Datasets (auch in anderen
            # Mount-Namensräumen, z. B. Dienste mit ProtectSystem)
            mounted = system.capture(["zfs", "mount"], check=False).strip()
            spaces = system.capture(["sh", "-c", f"grep -l ' {pool.name}[/ ]' /proc/[0-9]*/mountinfo 2>/dev/null | "
                                     "cut -d/ -f3 | xargs -r ps -o pid=,comm= -p"], check=False).strip()
            failed.append((pool.name, "\n".join(x for x in (err.strip(), mounted, spaces) if x)))
    return failed


# --- Verschlüsselung --------------------------------------------------------------

def locked(system):
    """Encryption Roots ohne geladenen Schlüssel: [(Dataset, keyformat)]."""
    result = []
    for line in system.capture(["zfs", "list", "-H", "-o", "name,encryptionroot,keystatus,keyformat"],
                               check=False).splitlines():
        parts = line.split("\t")
        if len(parts) == 4 and parts[0] == parts[1] and parts[2] == "unavailable":
            result.append((parts[0], parts[3]))
    return result


def _clean(text):
    return re.sub(r"[\s\-·.:|]+", "", text).lower()


def line_check(number, line, prefix=None):
    """Prüfzeichen einer Zeile (1-basiert) wie auf dem Ausdruck (ADR 0025)."""
    prefix = product.RECOVERY_KEY_CHECK if prefix is None else prefix
    return hashlib.sha256(f"{prefix}:{number}:{line}".encode()).hexdigest()[:CHECK_HEX]


def parse_key_line(number, text, prefix=None):
    """Eine Zeile des Ausdrucks (16 Zeichen + 2 Prüfzeichen) → 16 Zeichen."""
    s = _clean(text)
    bad = sorted({c for c in s if c not in "0123456789abcdef"})
    if bad:
        raise RecoveryError(_("Zeile {n}: nur 0–9 und a–f, nicht {chars}").format(n=number, chars=", ".join(bad)))
    if len(s) != LINE_HEX + CHECK_HEX:
        raise RecoveryError(_("Zeile {n}: {count} Zeichen statt 16 und 2 Prüfzeichen").format(n=number, count=len(s)))
    if line_check(number, s[:LINE_HEX], prefix) != s[LINE_HEX:]:
        raise RecoveryError(_("Zeile {n}: Prüfzeichen stimmen nicht, bitte mit dem Ausdruck vergleichen").format(n=number))
    return s[:LINE_HEX]


def parse_key(text, prefix=None):
    """Ganzer Schlüssel: 64 Hex-Zeichen ohne oder 72 mit Prüfzeichen."""
    s = _clean(text)
    if len(s) == KEY_LINES * LINE_HEX and re.fullmatch(r"[0-9a-f]+", s):
        return s
    step = LINE_HEX + CHECK_HEX
    if len(s) == KEY_LINES * step:
        return "".join(parse_key_line(n + 1, s[n * step:(n + 1) * step], prefix) for n in range(KEY_LINES))
    raise RecoveryError(_("{count} Zeichen: erwartet 64 (nur Schlüssel) oder 72 (4 Zeilen mit Prüfzeichen)")
                        .format(count=len(s)))


def unlock(system, dataset, key):
    """Schlüssel laden (über stdin), danach einhängen, was eingehängt gehört."""
    code, _out, err = system.call(["zfs", "load-key", "-L", "prompt", dataset], input=key + "\n")
    if code != 0:
        raise RecoveryError(err.strip() or _("Schlüssel passt nicht"))
    if mounted_root(system):
        system.call(["zfs", "mount", "-a"])


def clevis_key(system, jwe):
    """Schlüssel aus einer Clevis-Bindung (Tang, SSS); braucht Netz zum Tang."""
    try:
        data = Path(jwe).read_text()
    except OSError as e:
        raise RecoveryError(_("{path} nicht lesbar: {error}").format(path=jwe, error=e.strerror)) from e
    code, out, err = system.call(["clevis", "decrypt"], input=data)
    if code != 0:
        raise RecoveryError(_("clevis decrypt gescheitert (Tang erreichbar?): {error}").format(error=err.strip()))
    return out.strip()


def jwe_candidates(altroot=ALTROOT):
    """Clevis-Bindungen im eingehängten System (Pfade aus product.env)."""
    return [f"{altroot}{path}" for path in product.RECOVERY_KEY_JWE if Path(f"{altroot}{path}").is_file()]


# --- Boot Environments --------------------------------------------------------------

def boot_environments(system, pool):
    out = system.capture(["zfs", "list", "-H", "-o", "name", "-d", "1", "-t", "filesystem", f"{pool}/ROOT"], check=False)
    return out.split()[1:]


def snapshots(system, be):
    """[(Snapshot, Zeit, Art)] des Boot Environments, älteste zuerst."""
    out = system.capture(["zfs", "list", "-H", "-t", "snapshot", "-o", "name,creation,org.bashclub:be",
                          "-s", "createtxg", "-d", "1", be], check=False)
    result = []
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) == 3:
            result.append((parts[0], parts[1], "" if parts[2] == "-" else parts[2]))
    return result


def esps(system, pool):
    """ESP-Partitionen auf den Platten des Pools (wie bashclub-zbm-update)."""
    found = []
    for line in system.capture(["zpool", "list", "-vHPL", pool], check=False).splitlines():
        fields = line.split()
        if not fields or not fields[0].startswith("/dev/"):
            continue
        disk = system.capture(["lsblk", "-dno", "PKNAME", fields[0]], check=False).strip()
        if not disk:
            continue
        for part in block_devices(system, "NAME,PARTTYPE", f"/dev/{disk}"):
            if part.get("PARTTYPE", "").lower() == ESP_TYPE and part["NAME"] not in found:
                found.append(part["NAME"])
    return found


def clear_probe(system, pool):
    """Probe-Zustand von den ESPs löschen: Sonst startete ZFSBootMenu einmal
    das BE der Probe statt des gewählten bootfs."""
    mnt = STATE / "esp"
    mnt.mkdir(parents=True, exist_ok=True)
    for esp in esps(system, pool):
        if system.ok(["mount", "-t", "vfat", esp, str(mnt)]):
            for name in (PROBE_FILE, PROBE_FILE + ".new"):
                (mnt / name).unlink(missing_ok=True)
            system.call(["umount", str(mnt)])


def activate(system, be):
    pool = be.split("/", 1)[0]
    system.capture(["zpool", "set", f"bootfs={be}", pool])
    clear_probe(system, pool)


def clone(system, snapshot, name=None):
    """Snapshot als neues Boot Environment (Kinder mit gleichem Snapshot
    werden mitgeklont) und bootfs darauf; das bisherige BE bleibt unverändert."""
    be, _at, snap = snapshot.partition("@")
    parent = be.rsplit("/", 1)[0]
    new = f"{parent}/{name or 'recovery-' + time.strftime('%Y%m%d-%H%M%S')}"
    if system.ok(["zfs", "list", "-H", "-o", "name", new]):
        raise RecoveryError(_("{be} gibt es schon").format(be=new))
    system.capture(["zfs", "clone", "-o", "canmount=noauto", "-o", "mountpoint=/", snapshot, new])
    for child in system.capture(["zfs", "list", "-H", "-o", "name", "-r", "-t", "filesystem", be], check=False).split()[1:]:
        if system.ok(["zfs", "list", "-H", "-o", "name", f"{child}@{snap}"]):
            system.capture(["zfs", "clone", f"{child}@{snap}", new + child[len(be):]])
    activate(system, new)
    return new


def rollback(system, snapshot):
    """zfs rollback -r: Alles nach dem Snapshot im BE ist verloren (auch
    spätere Snapshots). Nur nach Bestätigung durch Abtippen."""
    system.capture(["zfs", "rollback", "-r", snapshot])


# --- chroot -------------------------------------------------------------------------

# rbind und als Sklave: Ein Aus- bzw. Einhängen unter altroot darf nicht zum
# Live-System zurücklaufen (/ ist „shared“; sonst hängt das umount nach dem
# chroot /dev/pts und /run des Live-Systems mit aus, gesehen im VM-Test)
BINDS = ("dev", "proc", "sys", "run")


def bind(system, altroot=ALTROOT, writable=True):
    """System unter altroot für chroot vorbereiten: /dev, /proc, /sys, /run,
    Namensauflösung des Live-Systems (nur schreibbar)."""
    for name in BINDS:
        target = f"{altroot}/{name}"
        if system.ok(["mountpoint", "-q", target]):
            continue
        system.capture(["mount", "--rbind", f"/{name}", target])
        system.capture(["mount", "--make-rslave", target])
    resolv = Path(f"{altroot}/etc/resolv.conf")
    saved = Path(f"{altroot}/etc/resolv.conf.bashclub-recovery")
    if writable and not saved.exists() and not saved.is_symlink():
        if resolv.exists() or resolv.is_symlink():
            resolv.rename(saved)
        resolv.write_bytes(Path("/etc/resolv.conf").read_bytes())


def unbind(system, altroot=ALTROOT):
    resolv = Path(f"{altroot}/etc/resolv.conf")
    saved = Path(f"{altroot}/etc/resolv.conf.bashclub-recovery")
    if saved.exists() or saved.is_symlink():
        resolv.unlink(missing_ok=True)
        saved.rename(resolv)
    for name in reversed(BINDS):
        target = f"{altroot}/{name}"
        if system.ok(["mountpoint", "-q", target]) and system.call(["umount", "--recursive", target])[0] != 0:
            system.call(["umount", "--recursive", "--lazy", target])


def chroot_shell(system, readonly, altroot=ALTROOT):
    bind(system, altroot, writable=not readonly)
    try:
        return system.interactive(["chroot", altroot, "/bin/bash", "-l"],
                                  env={"PS1": r"(chroot) \u@\h:\w\$ ", "BASHCLUB_RECOVERY": "1"})
    finally:
        unbind(system, altroot)


# --- Bootloader ---------------------------------------------------------------------

def rewrite_boot(system, pool, bios=True, efi=None, reformat=False, altroot=ALTROOT, out=print):
    """ESPs des Boot-Pools neu schreiben: wie der Installer, mit
    bashclub-zbm-update aus dem eingehängten System (shim, ZFSBootMenu,
    Speichertest, UEFI-Einträge), für BIOS syslinux und GPT-MBR. reformat:
    ESPs vorher neu formatieren (FAT32)."""
    if efi is None:
        efi = Path("/sys/firmware/efi").is_dir()
    found = esps(system, pool)
    if not found:
        raise RecoveryError(_("Keine ESP auf den Platten von {pool}").format(pool=pool))
    if not mounted_root(system, altroot):
        raise RecoveryError(_("Erst den Pool schreibbar importieren und das System einhängen"))
    if reformat:
        for esp in found:
            out(_("{esp}: FAT32 neu anlegen").format(esp=esp))
            system.capture(["mkfs.vfat", "-F", "32", "-n", "ESP", esp])
    bind(system, altroot)
    try:
        out(_("ZFSBootMenu auf {esps}").format(esps=", ".join(found)))
        system.capture(["chroot", altroot, "bashclub-zbm-update", "--install", *(["--bios"] if bios else []),
                        *([] if efi else ["--no-efi-entries"]), *found])
        if bios:
            for esp in found:
                disk = system.capture(["lsblk", "-dno", "PKNAME", esp]).strip()
                number = system.capture(["lsblk", "-dno", "PARTN", esp]).strip()
                out(_("{esp}: syslinux für BIOS").format(esp=esp))
                system.capture(["chroot", altroot, "syslinux", "--install", "--directory", "/syslinux", esp])
                system.capture(["sgdisk", "-A", f"{number}:set:2", f"/dev/{disk}"])
                system.capture(["dd", "bs=440", "count=1", "conv=notrunc",
                                f"if={altroot}/usr/lib/syslinux/mbr/gptmbr.bin", f"of=/dev/{disk}"])
    finally:
        unbind(system, altroot)
    clear_probe(system, pool)
    return found


def boot_entry(system):
    """Nummer des UEFI-Eintrags „<marke> 1“ (ZFSBootMenu der ersten Platte,
    angelegt von bashclub-zbm-update) oder None."""
    for line in system.capture(["efibootmgr"], check=False).splitlines():
        found = re.match(r"Boot([0-9A-F]{4})\*?\s+([^\t]*)", line)
        if found and re.fullmatch(r"[\w.-]+ 1", found.group(2).strip()):
            return found.group(1)
    return None


def power(system, how):
    """Neustart (b) bzw. Ausschalten (o) über den Kernel, wie der Installer:
    Das Live-System bliebe sonst nach poweroff.target stehen. Sicher, weil die
    Pools exportiert sind."""
    system.call(["sh", "-c", f"sync; sleep 1; echo {how} >/proc/sysrq-trigger"])


# --- Diagnose -----------------------------------------------------------------------

DIAGNOSTICS = (
    ("lsblk.txt", ["lsblk", "-o", "NAME,SIZE,TYPE,FSTYPE,LABEL,PARTTYPE,MODEL,SERIAL,MOUNTPOINTS"]),
    ("blkid.txt", ["blkid"]),
    ("zpool-import.txt", ["zpool", "import"]),
    ("zpool-status.txt", ["zpool", "status", "-v"]),
    ("zpool-get.txt", ["zpool", "get", "all"]),
    ("zpool-history.txt", ["zpool", "history", "-il"]),
    ("zfs-list.txt", ["zfs", "list", "-t", "all", "-o",
                      "name,used,avail,refer,mountpoint,canmount,encryption,keystatus,org.bashclub:be"]),
    ("dmesg.txt", ["dmesg"]),
    ("journal-live.txt", ["journalctl", "-b", "--no-pager"]),
    ("efibootmgr.txt", ["efibootmgr", "-v"]),
    ("secureboot.txt", ["mokutil", "--sb-state"]),
    ("ip.txt", ["ip", "addr"]),
    ("lspci.txt", ["lspci", "-nnk"]),
)


def collect(system, target=STATE, altroot=ALTROOT):
    """Diagnose als tar.gz: Platten, Pools, Logs des Live-Systems und – wenn
    eingehängt – Journal des installierten Systems (letzte zwei Starts),
    Zustand von bashclub-be, Inhalt der ESPs. Keine Schlüssel, keine
    Konfigurationsdateien mit Geheimnissen."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    work = STATE / f"diagnose-{stamp}"
    work.mkdir(parents=True, exist_ok=True)
    for name, argv in DIAGNOSTICS:
        code, out, err = system.call(argv)
        (work / name).write_text(out + (f"\n# Rückgabe {code}\n{err}" if code else ""))
    root = mounted_root(system, altroot)
    if root:
        journal = f"{altroot}/var/log/journal"
        for boot in ("-1", "0"):
            code, out, err = system.call(["journalctl", "-D", journal, "-b", boot, "--no-pager", "-n", "20000"])
            (work / f"journal-system-boot{boot}.txt").write_text(out or err)
        system.call(["sh", "-c", 'cp -r "$1"/var/lib/bashclub-be "$2"/var-lib-bashclub-be 2>/dev/null; '
                     'cp -r "$1"/var/log/bashclub-be "$2"/var-log-bashclub-be 2>/dev/null; '
                     'cp "$1"/var/log/apt/history.log "$1"/etc/os-release "$2"/ 2>/dev/null; true', "sh", altroot, str(work)])
        (work / "system.txt").write_text(f"{root}\n")
    mnt = STATE / "esp"
    mnt.mkdir(parents=True, exist_ok=True)
    pools = {pool.name for pool in imported(system)}
    for pool in pools:
        for esp in esps(system, pool):
            if system.ok(["mount", "-o", "ro", "-t", "vfat", esp, str(mnt)]):
                _code, out, _err = system.call(["find", str(mnt), "-printf", "%M %10s %TF %TH:%TM %P\n"])
                name = esp.replace("/", "_").strip("_")
                (work / f"esp-{name}.txt").write_text(out)
                for extra in ("syslinux/syslinux.cfg", PROBE_FILE):
                    if (mnt / extra).is_file():
                        (work / f"esp-{name}-{extra.replace('/', '_')}").write_bytes((mnt / extra).read_bytes())
                system.call(["umount", str(mnt)])
    Path(target).mkdir(parents=True, exist_ok=True)
    archive = Path(target) / f"diagnose-{stamp}.tar.gz"
    system.capture(["tar", "-czf", str(archive), "-C", str(STATE), work.name])
    system.call(["rm", "-r", "--", str(work)])
    return archive


def removable_targets(system):
    """Partitionen für die Diagnose (USB-Stick u. Ä.): FAT, exFAT, ext4, nicht
    eingehängt, nicht das Installationsmedium."""
    found = []
    for dev in block_devices(system, "NAME,TYPE,FSTYPE,SIZE,LABEL,PARTTYPE,MOUNTPOINTS"):
        if dev.get("TYPE") == "part" and dev.get("FSTYPE") in ("vfat", "exfat", "ext4") \
                and not dev.get("MOUNTPOINTS") and dev.get("PARTTYPE", "").lower() != ESP_TYPE:
            found.append((dev["NAME"], f"{dev['NAME']}  {dev.get('SIZE', '')}  {dev['FSTYPE']}  {dev.get('LABEL', '')}".rstrip()))
    return found


def copy_to_partition(system, archive, device):
    mnt = STATE / "usb"
    mnt.mkdir(parents=True, exist_ok=True)
    system.capture(["mount", device, str(mnt)])
    try:
        system.capture(["cp", str(archive), str(mnt)])
        system.call(["sync"])
    finally:
        system.call(["umount", str(mnt)])
    return f"{device}:/{Path(archive).name}"


# --- SSH --------------------------------------------------------------------------------

def one_time_password(length=16):
    raw = "".join(secrets.choice(PASSWORD_ALPHABET) for _i in range(length))
    return "-".join(raw[i:i + 4] for i in range(0, length, 4))


def valid_keys(system, text):
    """Öffentliche SSH-Schlüssel aus Text (eine Zeile je Schlüssel), geprüft mit ssh-keygen."""
    keys = []
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            code, _out, _err = system.call(["ssh-keygen", "-l", "-f", "/dev/stdin"], input=line + "\n")
            if code == 0:
                keys.append(line)
    return keys


def fetch_keys(system, url):
    code, out, err = system.call(["curl", "-fsSL", "--max-time", "20", url])
    if code != 0:
        raise RecoveryError(_("{url} nicht ladbar: {error}").format(url=url, error=err.strip()))
    keys = valid_keys(system, out)
    if not keys:
        raise RecoveryError(_("Unter {url} steht kein gültiger SSH-Schlüssel").format(url=url))
    return keys


def ssh_on(system, keys=(), password=False):
    """sshd für die Dauer der Wiederherstellung: neue Host-Schlüssel je Start,
    root nur mit Schlüssel, auf Wunsch Nutzer „recovery“ mit Einmal-Passwort
    (sudo). Alles liegt im RAM des Live-Systems und ist nach dem Neustart weg.
    Rückgabe: (Passwort oder None, Fingerabdrücke der Host-Schlüssel)."""
    STATE.mkdir(parents=True, exist_ok=True)
    if not (STATE / "hostkeys").exists():
        system.call(["sh", "-c", "rm -f /etc/ssh/ssh_host_*"])
        system.capture(["ssh-keygen", "-A"])
        (STATE / "hostkeys").write_text("")
    if keys:
        AUTHORIZED_KEYS.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        old = AUTHORIZED_KEYS.read_text().splitlines() if AUTHORIZED_KEYS.exists() else []
        AUTHORIZED_KEYS.write_text("\n".join([*old, *(k for k in keys if k not in old)]) + "\n")
        AUTHORIZED_KEYS.chmod(0o600)
    secret = None
    if password:
        secret = one_time_password()
        if not system.ok(["id", RECOVERY_USER]):
            system.capture(["useradd", "-m", "-s", "/bin/bash", RECOVERY_USER])
        system.capture(["chpasswd"], input=f"{RECOVERY_USER}:{secret}\n")
        SUDOERS.write_text(f"{RECOVERY_USER} ALL=(ALL) NOPASSWD:ALL\n")
        SUDOERS.chmod(0o440)
    with_password = password or SUDOERS.exists()
    SSHD_DROPIN.parent.mkdir(parents=True, exist_ok=True)
    SSHD_DROPIN.write_text(sshd_config(with_password, "root" + (f" {RECOVERY_USER}" if with_password else "")))
    system.call(["systemctl", "unmask", "ssh.service"])
    system.capture(["systemctl", "restart", "ssh.service"])
    return secret, fingerprints(system)


def sshd_config(password, users):
    """Vor den übrigen Drop-ins (erster Wert gilt): Passwort nur für recovery."""
    return ("# bashclub-recovery: nur solange die Wiederherstellung läuft (Live-System)\n"
            f"AllowUsers {users}\n"
            "PermitRootLogin prohibit-password\n"
            f"PasswordAuthentication {'yes' if password else 'no'}\n"
            "KbdInteractiveAuthentication no\n")


def ssh_off(system):
    system.call(["systemctl", "stop", "ssh.service", "ssh.socket"])
    system.call(["systemctl", "mask", "ssh.service"])
    AUTHORIZED_KEYS.unlink(missing_ok=True)
    SUDOERS.unlink(missing_ok=True)
    SSHD_DROPIN.unlink(missing_ok=True)
    if system.ok(["id", RECOVERY_USER]):
        system.call(["userdel", "-r", RECOVERY_USER])


def ssh_active(system):
    return system.ok(["systemctl", "is-active", "-q", "ssh.service"])


def fingerprints(system):
    out = system.capture(["sh", "-c", "for k in /etc/ssh/ssh_host_*_key.pub; do ssh-keygen -l -f \"$k\"; done"],
                         check=False)
    return [line.strip() for line in out.splitlines() if line.strip()]


def addresses(system):
    """IPv4/IPv6-Adressen außer Loopback."""
    result = []
    for line in system.capture(["ip", "-o", "addr", "show", "scope", "global"], check=False).splitlines():
        parts = line.split()
        if len(parts) >= 4:
            result.append(f"{parts[1]}: {parts[3].split('/')[0]}")
    return result


# --- Erweiterungen ----------------------------------------------------------------------

def extensions(directory=EXTENSIONS, language=None):
    """Menüpunkte eines abgeleiteten Produkts: ausführbare Dateien in
    recovery.d mit Zeilen „# label: …“ bzw. „# label[en]: …“."""
    language = language or i18n.language()
    found = []
    for path in sorted(Path(directory).glob("*")) if Path(directory).is_dir() else []:
        if not path.is_file() or not os.access(path, os.X_OK):
            continue
        labels = {}
        for line in path.read_text(errors="replace").splitlines()[:20]:
            m = re.match(r"#\s*label(?:\[([a-z]{2})\])?:\s*(.+)", line)
            if m:
                labels[m.group(1) or ""] = m.group(2).strip()
        found.append((path, labels.get(language) or labels.get("") or path.name))
    return found


# --- Menü --------------------------------------------------------------------------

def _yes(ui, text, default_no=True):
    try:
        return ui.yesno(text, default_no=default_no)
    except wizard.Back:
        return False


class Menu:
    """Geführtes Menü; jede Aktion fängt Fehler und zeigt sie an."""

    def __init__(self, ui, system, language=None):
        self.ui, self.system = ui, system
        self.language = language or "de"

    # Zustand für die Kopfzeile
    def summary(self):
        lines = []
        for pool in imported(self.system):
            mode = _("nur lesen") if pool.readonly else _("schreibbar")
            lines.append(_("Pool {pool}: importiert ({mode}), {health}").format(pool=pool.name, mode=mode,
                                                                                 health=pool.health))
        if not lines:
            lines.append(_("Kein Pool importiert."))
        root = mounted_root(self.system)
        if root:
            lines.append(_("System {be} unter {path}").format(be=root, path=ALTROOT))
        for dataset, _fmt in locked(self.system):
            lines.append(_("Gesperrt: {dataset} (Schlüssel nötig)").format(dataset=dataset))
        if ssh_active(self.system):
            lines.append(_("SSH offen: {addresses}").format(addresses=", ".join(addresses(self.system)) or "-"))
        return "\n".join(lines)

    def run(self):
        """Hauptmenü bis Neustart/Ausschalten (Rückgabe REBOOT/POWEROFF) oder Shell (0)."""
        self.language_step()
        while True:
            pools = imported(self.system)
            writable = any(not p.readonly for p in pools)
            options = [("overview", _("Platten und Pools anzeigen")),
                       ("import", _("Pool importieren") if not pools else _("Pool exportieren / anderen importieren"))]
            if locked(self.system):
                options.append(("unlock", _("Verschlüsselte Daten entsperren")))
            if pools:
                options += [("be", _("Boot Environments: anzeigen, Standard, zurückrollen")),
                            ("chroot", _("Shell im installierten System (chroot, mit Netz)"))]
            if writable:
                options.append(("boot", _("Bootloader neu schreiben (ESP, ZFSBootMenu, syslinux)")))
            if pools:
                options.append(("scrub", _("Pool prüfen (Status, Scrub)")))
            options += [("diagnose", _("Diagnose sammeln (USB-Stick, scp)")),
                        ("network", _("Netzwerk einrichten")),
                        ("ssh", _("SSH-Zugang schließen") if ssh_active(self.system)
                         else _("SSH-Zugang für Fernwartung öffnen"))]
            ext = extensions(language=self.language)
            options += [(f"ext{i}", label) for i, (_path, label) in enumerate(ext)]
            options += [("shell", _("Shell (Live-System, zurück mit exit)")),
                        ("language", _("Sprache und Tastatur")),
                        ("reboot", _("Pools exportieren und neu starten")),
                        ("poweroff", _("Pools exportieren und ausschalten"))]
            try:
                choice = self.ui.choose(_("Wiederherstellung") + "\n\n" + self.summary(), options)
            except wizard.Back:
                continue
            try:
                if choice in ("reboot", "poweroff"):
                    if self.leave(choice):
                        power(self.system, "b" if choice == "reboot" else "o")
                        return REBOOT if choice == "reboot" else POWEROFF
                elif choice == "shell":
                    self.shell()
                elif choice.startswith("ext"):
                    self.extension(ext[int(choice[3:])][0])
                else:
                    getattr(self, f"do_{choice}")()
            except wizard.Back:
                continue
            except RecoveryError as e:
                self.ui.message(_("Fehler:") + f"\n\n{e}")

    # Schritte
    def language_step(self):
        options = [(code, name) for code, (name, _locale) in regions.LANGUAGES.items()]
        try:
            self.language = self.ui.choose("Sprache / Language:", options, default=self.language)
        except wizard.Back:
            pass
        i18n.set_language(self.language)
        locale = regions.LANGUAGES[self.language][1]
        available = self.system.capture(["locale", "-a"], check=False).lower().replace("-", "")
        os.environ["LANG"] = locale if locale.lower().replace("-", "") in available else "C.UTF-8"
        suggested = regions.COUNTRIES[regions.LANGUAGE_COUNTRY[self.language]][2]
        layouts = [suggested, *sorted(k for k in regions.KEYBOARDS if k != suggested)]
        try:
            layout = self.ui.choose(_("Tastatur:"), [(k, regions.keyboard_name(k, self.language)) for k in layouts],
                                    default=suggested)
            wizard.apply_keyboard(layout)
        except wizard.Back:
            pass

    def do_language(self):
        self.language_step()

    def do_overview(self):
        disks = self.system.capture(["lsblk", "-o", "NAME,SIZE,TYPE,FSTYPE,LABEL,MODEL"], check=False)
        pools = self.system.capture(["zpool", "status"], check=False).strip()
        found = importable(self.system)
        text = disks + "\n" + (pools or _("Kein Pool importiert.")) + "\n"
        if found:
            text += "\n" + _("Importierbar:") + "\n" + "\n".join(
                f"  {p['name']}  GUID {p['id']}  ({p['state']}{', ' + p['status'] if p['status'] else ''})"
                for p in found)
        self.ui.message(text)

    def do_import(self):
        pools = imported(self.system)
        if pools:
            if not _yes(self.ui, _("Importierte Pools ({names}) exportieren?").format(
                    names=", ".join(p.name for p in pools)), default_no=False):
                return
            failed = export_pools(self.system)
            if failed:
                raise RecoveryError("\n".join(f"{name}: {err}" for name, err in failed))
            return
        found = importable(self.system)
        if not found:
            self.ui.message(_("Kein importierbarer Pool gefunden."))
            return
        choices = pool_choices(self.system, found)
        question = _("Welchen Pool importieren?")
        if any(is_guid(key) for key, _text in choices):
            question += "\n" + _("Mehrere Pools tragen denselben Namen: Auswahl per GUID.")
        default = "rpool" if any(key == "rpool" for key, _text in choices) else choices[0][0]
        pool = self.ui.choose(question, choices, default=default)
        mode = self.ui.choose(_("Wie importieren?"), [
            ("rw", _("schreibbar: zurückrollen, Bootloader, chroot mit apt")),
            ("ro", _("nur lesen: nur ansehen und sichern, ändert nichts am Pool"))], default="rw")
        try:
            name = import_pool(self.system, pool, readonly=mode == "ro")
        except RecoveryError as e:
            if not needs_force(str(e)):
                raise
            if not _yes(self.ui, _("Der Pool scheint von einem anderen System benutzt zu werden:") + f"\n\n{e}\n\n"
                        + _("Nur fortfahren, wenn das installierte System sicher nicht läuft (sonst wird der Pool "
                            "beschädigt). Trotzdem importieren (-f)?")):
                return
            name = import_pool(self.system, pool, readonly=mode == "ro", force=True)
        text = _("Pool {pool} importiert.").format(pool=name)
        if bootfs(self.system, name):
            bes = boot_environments(self.system, name)
            be = bootfs(self.system, name)
            if len(bes) > 1:
                be = self.ui.choose(_("Welches Boot Environment einhängen?"),
                                    [(b, b + (" (bootfs)" if b == be else "")) for b in bes], default=be)
            text += "\n" + _("System {be} unter {path} eingehängt.").format(be=mount_system(self.system, name, be),
                                                                           path=ALTROOT)
        still = locked(self.system)
        if still:
            text += "\n\n" + _("Verschlüsselte Daten: {datasets}. Zum Entsperren braucht es die Passphrase bzw. "
                               "den Wiederherstellungsschlüssel (Ausdruck) oder eine erreichbare Tang-Bindung.") \
                .format(datasets=", ".join(d for d, _f in still))
        self.ui.message(text)

    def do_unlock(self):
        still = locked(self.system)
        if not still:
            self.ui.message(_("Nichts gesperrt."))
            return
        dataset = still[0][0] if len(still) == 1 else self.ui.choose(
            _("Welche Daten entsperren?"), [(d, f"{d} ({fmt})") for d, fmt in still])
        options = [("recovery", _("Wiederherstellungsschlüssel (Ausdruck, zeilenweise mit Prüfzeichen)")),
                   ("passphrase", _("Passphrase bzw. Schlüssel ohne Prüfzeichen (Eingabe verdeckt)"))]
        jwes = jwe_candidates() if mounted_root(self.system) else []
        options += [(f"jwe:{j}", _("Clevis/Tang: {path} (Netz zum Tang nötig)").format(path=j[len(ALTROOT):]))
                    for j in jwes]
        how = self.ui.choose(_("Wie entsperren?") + "\n\n" + _(
            "Ohne Schlüssel lassen sich verschlüsselte Daten nicht lesen; der Wiederherstellungsschlüssel "
            "steht auf dem Ausdruck."), options)
        if how == "recovery":
            key = "".join(self.key_line(n) for n in range(1, KEY_LINES + 1))
        elif how == "passphrase":
            key = self.ui.password(_("Passphrase für {dataset}:").format(dataset=dataset))
            if re.fullmatch(r"[0-9a-f]{64}|[0-9a-f]{72}", _clean(key)):
                key = parse_key(key)        # Ausdruck in einem Stück, Prüfzeichen werden geprüft
        else:
            self.ui.info(_("Frage den Tang-Server …"))
            key = clevis_key(self.system, how[4:])
        unlock(self.system, dataset, key)
        self.ui.message(_("{dataset} entsperrt.").format(dataset=dataset))

    def key_line(self, number):
        """Eine Zeile des Ausdrucks, sichtbar (ADR 0025), Fehler sofort melden."""
        while True:
            text = self.ui.ask(_("Wiederherstellungsschlüssel, Zeile {n} von 4 (16 Zeichen und die 2 Prüfzeichen "
                                 "dahinter; Leerzeichen egal):").format(n=number))
            try:
                return parse_key_line(number, text)
            except RecoveryError as e:
                self.ui.message(str(e))

    def do_be(self):
        pools = [p for p in imported(self.system) if bootfs(self.system, p.name)]
        if not pools:
            raise RecoveryError(_("Kein Boot-Pool importiert."))
        pool = pools[0]
        current = bootfs(self.system, pool.name)
        text = []
        for be in boot_environments(self.system, pool.name):
            text.append(be + (" (bootfs)" if be == current else ""))
            text += [f"    {s.split('@', 1)[1]:32} {t}  {kind}" for s, t, kind in snapshots(self.system, be)]
        actions = [("show", _("nur anzeigen"))]
        if not pool.readonly:
            actions += [("activate", _("anderes Boot Environment als Standard (bootfs)")),
                        ("clone", _("auf einen Snapshot zurück: als neues Boot Environment (empfohlen)")),
                        ("rollback", _("auf einen Snapshot zurück: zfs rollback (verwirft alles danach)"))]
        action = self.ui.choose("\n".join(text[:14]) + ("\n…" if len(text) > 14 else ""), actions, default="show")
        if action == "show":
            self.ui.message("\n".join(text))
        elif action == "activate":
            be = self.ui.choose(_("Standard beim nächsten Start:"),
                                [(b, b) for b in boot_environments(self.system, pool.name)], default=current)
            if _yes(self.ui, _("bootfs auf {be} setzen?").format(be=be)):
                activate(self.system, be)
                self.ui.message(_("Beim nächsten Start: {be}").format(be=be))
        else:
            snaps = [(s, f"{s}  {t}") for be in boot_environments(self.system, pool.name)
                     for s, t, _k in reversed(snapshots(self.system, be))]
            if not snaps:
                raise RecoveryError(_("Keine Snapshots vorhanden."))
            snapshot = self.ui.choose(_("Zurück auf welchen Stand?"), snaps)
            if action == "clone":
                if _yes(self.ui, _("{snapshot} als neues Boot Environment klonen und als Standard setzen? Das "
                                   "bisherige bleibt unverändert.").format(snapshot=snapshot)):
                    new = clone(self.system, snapshot)
                    self.ui.message(_("Neues Boot Environment {be}, startet beim nächsten Mal.").format(be=new))
            else:
                word = snapshot.split("@", 1)[1]
                typed = self.ui.ask(_("zfs rollback verwirft alle Änderungen und Snapshots nach {snapshot}.\n"
                                      "Zum Bestätigen den Namen des Snapshots ({word}) eintippen:")
                                    .format(snapshot=snapshot, word=word))
                if typed.strip() != word:
                    self.ui.message(_("Nicht bestätigt, nichts geändert."))
                    return
                rollback(self.system, snapshot)
                self.ui.message(_("Zurückgerollt auf {snapshot}.").format(snapshot=snapshot))

    def do_chroot(self):
        if not mounted_root(self.system):
            raise RecoveryError(_("Kein System eingehängt (Pool mit bootfs importieren)."))
        readonly = any(p.readonly for p in imported(self.system))
        print("\033[2J\033[H" + _("chroot in {be}; zurück ins Menü mit exit.").format(be=mounted_root(self.system)),
              flush=True)
        chroot_shell(self.system, readonly)

    def do_boot(self):
        pools = [p for p in imported(self.system) if not p.readonly and bootfs(self.system, p.name)]
        if not pools:
            raise RecoveryError(_("Erst den Boot-Pool schreibbar importieren."))
        pool = pools[0].name
        found = esps(self.system, pool)
        bios = _yes(self.ui, _("Auch für Legacy-BIOS einrichten (syslinux)? Standard bei Installationen "
                               "mit uefi+bios."), default_no=False)
        reformat = False
        if _yes(self.ui, _("ESPs vorher neu formatieren (nur bei beschädigtem Dateisystem nötig)?")):
            word = wizard.confirm_word()
            typed = self.ui.ask(_("Alles auf {esps} wird gelöscht und neu geschrieben. Zum Bestätigen {word} "
                                  "eintippen:").format(esps=", ".join(found), word=word))
            reformat = wizard._plain(typed.strip().upper()) == wizard._plain(word.upper())
            if not reformat:
                self.ui.message(_("Nicht bestätigt, ESPs werden nicht formatiert."))
        if not _yes(self.ui, _("ZFSBootMenu auf {esps} neu schreiben?").format(esps=", ".join(found)),
                    default_no=False):
            return
        lines = []
        rewrite_boot(self.system, pool, bios=bios, reformat=reformat, out=lines.append)
        self.ui.message("\n".join(lines) + "\n\n" + _("Bootloader neu geschrieben."))

    def do_scrub(self):
        pool = self.ui.choose(_("Welcher Pool?"), [(p.name, p.name) for p in imported(self.system)])
        status = self.system.capture(["zpool", "status", "-v", pool], check=False)
        readonly = any(p.readonly for p in imported(self.system) if p.name == pool)
        if readonly or "scrub in progress" in status:
            self.ui.message(status)
            return
        if _yes(self.ui, status + "\n" + _("Scrub starten (liest alle Daten, läuft im Hintergrund)?")):
            self.system.capture(["zpool", "scrub", pool])
            self.ui.message(self.system.capture(["zpool", "status", pool], check=False))

    def do_diagnose(self):
        self.ui.info(_("Sammle Diagnose …"))
        archive = collect(self.system)
        targets = removable_targets(self.system)
        options = [(dev, label) for dev, label in targets] + [
            ("scp", _("per scp auf einen anderen Rechner")),
            ("keep", _("hier lassen ({path}, per SSH abholbar)").format(path=archive))]
        where = self.ui.choose(_("Diagnose {name}: wohin?").format(name=archive.name), options, default="keep")
        if where == "scp":
            target = self.ui.ask(_("Ziel für scp (benutzer@rechner:pfad):"))
            print("\033[2J\033[H", flush=True)
            if self.system.interactive(["scp", "-o", "StrictHostKeyChecking=accept-new", str(archive), target]) != 0:
                raise RecoveryError(_("scp gescheitert"))
            self.ui.message(_("Kopiert nach {target}.").format(target=target))
        elif where != "keep":
            self.ui.message(_("Kopiert nach {target}.").format(target=copy_to_partition(self.system, archive, where)))
        else:
            self.ui.message(_("Liegt unter {path}.").format(path=archive))

    def do_network(self):
        info = "\n".join(addresses(self.system)) or _("keine Adresse")
        route = self.system.capture(["ip", "route", "show", "default"], check=False).strip() or _("keine Default-Route")
        action = self.ui.choose(_("Netz:") + f"\n{info}\n{route}", [
            ("nmtui", _("Verbindung bearbeiten (nmtui: DHCP, feste Adresse, WLAN)")),
            ("test", _("Verbindung prüfen (Gateway, deb.debian.org)"))])
        if action == "nmtui":
            self.system.interactive(["nmtui"], env={"NEWT_COLORS": product.NEWT_COLORS})
        else:
            gateway = route.split()[2] if route.startswith("default via") else ""
            lines = [(_("Gateway {gw}: erreichbar") if gateway and self.system.ok(["ping", "-c", "2", "-W", "2", gateway])
                      else _("Gateway {gw}: nicht erreichbar")).format(gw=gateway or "-"),
                     _("deb.debian.org: erreichbar") if self.system.ok(["curl", "-fsS", "-o", "/dev/null", "--max-time", "10",
                                                                         "https://deb.debian.org/debian/"])
                     else _("deb.debian.org: nicht erreichbar")]
            self.ui.message("\n".join(lines))

    def do_ssh(self):
        if ssh_active(self.system):
            if _yes(self.ui, _("SSH-Zugang schließen (Schlüssel und Einmal-Passwort entfernen)?"), default_no=False):
                ssh_off(self.system)
            return
        if not addresses(self.system):
            self.ui.message(_("Keine Netzadresse: erst das Netz einrichten."))
            return
        how = self.ui.choose(_("Zugang per SSH, nur solange die Wiederherstellung läuft (alles liegt im RAM und ist "
                               "nach dem Neustart weg):"), [
            ("url", _("öffentlichen Schlüssel von einer Adresse laden (z. B. https://…/user.keys)")),
            ("key", _("öffentlichen Schlüssel eintippen bzw. einfügen")),
            ("password", _("Einmal-Passwort für den Nutzer recovery (sudo)"))])
        keys, password = [], how == "password"
        if how == "url":
            url = self.ui.ask(_("Adresse der Schlüssel:"))
            self.ui.info(_("Lade {url} …").format(url=url))
            keys = fetch_keys(self.system, url)
        elif how == "key":
            keys = valid_keys(self.system, self.ui.ask(_("Öffentlicher Schlüssel (ssh-ed25519 AAAA…):")))
            if not keys:
                raise RecoveryError(_("Kein gültiger öffentlicher Schlüssel."))
        secret, prints = ssh_on(self.system, keys, password)
        self.ui.message(self.ssh_text(secret, prints))

    def ssh_text(self, secret, prints):
        user = RECOVERY_USER if secret else "root"
        lines = [_("SSH offen:")] + [f"  ssh {user}@{a.split(': ', 1)[1]}" for a in addresses(self.system)]
        if secret:
            lines += ["", _("Einmal-Passwort für {user}: {password}").format(user=RECOVERY_USER, password=secret)]
        lines += ["", _("Fingerabdrücke des Servers (beim ersten Verbinden vergleichen):")] + [f"  {p}" for p in prints]
        lines += ["", _("Dort weiter mit: sudo bashclub-recovery")]
        return "\n".join(lines)

    def shell(self):
        print("\033[2J\033[H" + _("Shell des Live-Systems; zurück ins Menü mit exit. Pools liegen unter {path}.")
              .format(path=ALTROOT), flush=True)
        self.system.interactive(["bash", "-l"])

    def extension(self, path):
        print("\033[2J\033[H", flush=True)
        pools = [p.name for p in imported(self.system)]
        self.system.interactive([str(path)], env={"BASHCLUB_RECOVERY_ROOT": ALTROOT,
                                                  "BASHCLUB_RECOVERY_POOLS": " ".join(pools),
                                                  "BASHCLUB_RECOVERY_LANGUAGE": self.language})
        input(_("Weiter mit Enter …"))

    def leave(self, how):
        text = _("Pools exportieren und neu starten?") if how == "reboot" else _("Pools exportieren und ausschalten?")
        if not _yes(self.ui, text, default_no=False):
            return False
        failed = export_pools(self.system)
        if failed and _yes(self.ui, _("Export gescheitert:") + "\n" + "\n".join(f"{n}: {e}" for n, e in failed)
                           + "\n\n" + _("Erzwingen (-f)?")):
            failed = export_pools(self.system, force=True)
        if failed:
            raise RecoveryError(_("Pools nicht exportiert, bitte in der Shell prüfen."))
        if how == "reboot":
            entry = boot_entry(self.system)
            if entry:
                self.system.call(["efibootmgr", "-q", "-n", entry])
            else:
                self.ui.message(_("Installationsmedium entfernen bzw. im Bootmenü die Platte wählen; mit OK wird neu "
                                  "gestartet."))
        return True


# --- Befehle ohne Rückfrage ----------------------------------------------------------------

def parser():
    p = argparse.ArgumentParser(prog="bashclub-recovery", description=_("Wiederherstellung von der ISO"))
    sub = p.add_subparsers(dest="command")
    sub.add_parser("tui", help="Menü (Standard)")
    sub.add_parser("status")
    i = sub.add_parser("import")
    i.add_argument("pool", help="Name oder GUID (bei mehreren Pools desselben Namens)")
    i.add_argument("--readonly", action="store_true")
    i.add_argument("--force", action="store_true")
    i.add_argument("--no-mount", action="store_true")
    i.add_argument("--be")
    u = sub.add_parser("unlock", help="Schlüssel bzw. Passphrase auf stdin")
    u.add_argument("dataset")
    u.add_argument("--recovery-key", action="store_true", help="Ausdruck: 64 Zeichen oder 72 mit Prüfzeichen")
    u.add_argument("--clevis", metavar="JWE")
    b = sub.add_parser("be")
    b.add_argument("action", choices=["list", "activate", "clone", "rollback"])
    b.add_argument("target", nargs="?")
    b.add_argument("--name")
    b.add_argument("--yes", action="store_true")
    o = sub.add_parser("boot")
    o.add_argument("--no-bios", action="store_true")
    o.add_argument("--no-efi", action="store_true")
    o.add_argument("--format", action="store_true")
    o.add_argument("--yes", action="store_true")
    s = sub.add_parser("scrub")
    s.add_argument("pool")
    d = sub.add_parser("diagnose")
    d.add_argument("--to", default=str(STATE))
    h = sub.add_parser("ssh")
    h.add_argument("state", choices=["on", "off"])
    h.add_argument("--key-url")
    h.add_argument("--key", action="append", default=[])
    h.add_argument("--password", action="store_true")
    sub.add_parser("export")
    sub.add_parser("reboot")
    sub.add_parser("poweroff")
    return p


def _boot_pool(system):
    for pool in imported(system):
        if bootfs(system, pool.name):
            return pool
    raise RecoveryError(_("Kein Boot-Pool importiert."))


def cmdline_value(name, path="/proc/cmdline"):
    try:
        words = Path(path).read_text().split()
    except OSError:
        return None
    for word in words:
        if word.startswith(name + "="):
            return word.split("=", 1)[1]
    return None


def autostart_ssh(system, ui, url):
    """bashclub.recovery.keys=<URL> auf der Kernel-Zeile: SSH sofort öffnen,
    sobald das Netz steht (bis 2 min)."""
    for _attempt in range(24):
        if addresses(system):
            try:
                return ssh_on(system, fetch_keys(system, url))
            except RecoveryError:
                pass
        time.sleep(5)
    if ui:
        ui.message(_("SSH-Schlüssel von {url} nicht ladbar.").format(url=url))
    return None


def main(argv, ui=None, system=None, language=None):
    args = parser().parse_args(argv)
    system = system or System()
    if args.command in (None, "tui"):
        ui = ui or wizard.WhiptailUI()
        url = cmdline_value("bashclub.recovery.keys")
        if url and not ssh_active(system):
            ui.info(_("Öffne SSH mit den Schlüsseln von {url} …").format(url=url))
            autostart_ssh(system, ui, url)
        return Menu(ui, system, language).run()
    try:
        return _command(args, system)
    except RecoveryError as e:
        print(f"FEHLER {e}", file=sys.stderr)
        return FAILED


def _command(args, system):
    if args.command == "status":
        menu = Menu(None, system)
        print(menu.summary())
        for pool in imported(system):
            for be in boot_environments(system, pool.name):
                print(be + (" (bootfs)" if be == bootfs(system, pool.name) else ""))
        if ssh_active(system):
            print("\n".join(fingerprints(system)))
    elif args.command == "import":
        name = import_pool(system, args.pool, args.readonly, args.force)
        print(f"importiert: {name}" + (f" (GUID {args.pool})" if is_guid(args.pool) else ""))
        hostid = getattr(system, "hostid", None)
        print(f"Hostid des Pools übernommen: {hostid:08x}" if hostid else "Hostid des Pools unbekannt (Live-System ohne)")
        if not args.no_mount and bootfs(system, name):
            print(f"eingehängt: {mount_system(system, name, args.be)} unter {ALTROOT}")
        for dataset, _fmt in locked(system):
            print(f"gesperrt: {dataset}")
    elif args.command == "unlock":
        text = sys.stdin.readline().strip() if not args.clevis else ""
        key = clevis_key(system, args.clevis) if args.clevis else parse_key(text) if args.recovery_key else text
        unlock(system, args.dataset, key)
        print(f"entsperrt: {args.dataset}")
    elif args.command == "be":
        pool = _boot_pool(system)
        if args.action == "list":
            for be in boot_environments(system, pool.name):
                print(be + (" (bootfs)" if be == bootfs(system, pool.name) else ""))
                for snap, created, kind in snapshots(system, be):
                    print(f"  {snap}\t{created}\t{kind}")
        elif not args.target:
            raise RecoveryError("Ziel fehlt")
        elif args.action == "activate":
            activate(system, args.target)
            print(f"bootfs: {args.target}")
        elif args.action == "clone":
            print(f"bootfs: {clone(system, args.target, args.name)}")
        elif args.action == "rollback":
            if not args.yes:
                raise RecoveryError("zfs rollback verwirft alles nach dem Snapshot: nur mit --yes")
            rollback(system, args.target)
            print(f"zurückgerollt: {args.target}")
    elif args.command == "boot":
        if args.format and not args.yes:
            raise RecoveryError("--format löscht die ESPs: nur mit --yes")
        pool = _boot_pool(system)
        rewrite_boot(system, pool.name, bios=not args.no_bios, efi=False if args.no_efi else None,
                     reformat=args.format, out=print)
    elif args.command == "scrub":
        system.capture(["zpool", "scrub", args.pool])
        print(system.capture(["zpool", "status", args.pool], check=False))
    elif args.command == "diagnose":
        print(collect(system, args.to))
    elif args.command == "ssh":
        if args.state == "off":
            ssh_off(system)
            return OK
        keys = list(valid_keys(system, "\n".join(args.key)))
        if args.key_url:
            keys += fetch_keys(system, args.key_url)
        if not keys and not args.password:
            raise RecoveryError("--key, --key-url oder --password")
        secret, prints = ssh_on(system, keys, args.password)
        if secret:
            print(f"{RECOVERY_USER}: {secret}")
        print("\n".join(prints))
    elif args.command in ("export", "reboot", "poweroff"):
        failed = export_pools(system)
        if failed and args.command != "export":
            # Vor Neustart bzw. Ausschalten lieber erzwungen exportieren als gar nicht
            print("Export gescheitert, erzwinge (-f):\n" + "\n".join(f"{n}: {e}" for n, e in failed), file=sys.stderr)
            failed = export_pools(system, force=True)
        if failed:
            raise RecoveryError("; ".join(f"{n}: {e}" for n, e in failed))
        if args.command == "reboot":
            entry = boot_entry(system)
            if entry:
                system.call(["efibootmgr", "-q", "-n", entry])
            power(system, "b")
            return REBOOT
        if args.command == "poweroff":
            power(system, "o")
            return POWEROFF
    return OK
