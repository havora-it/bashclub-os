"""Platten des Rechners: Größe, Modell, Belegung (nur lesen)."""

import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path


# Art des Namens einer Platte: by-id (Seriennummer, WWN), by-path (Anschluss,
# z. B. virtio-blk ohne Seriennummer bei netcup), kernel (/dev/vda, kann sich
# beim nächsten Start ändern; nur, wenn es nichts Stabileres gibt)
BY_ID, BY_PATH, KERNEL = "by-id", "by-path", "kernel"
# Keine Installationsziele, auch wenn lsblk sie als disk führt
# (zram, RAM-Disks, eMMC-Bootbereiche, schreibgeschützte Geräte)
VIRTUAL = re.compile(r"(zram|ram|loop|nbd)\d|mmcblk\d+boot\d")


@dataclass
class Disk:
    by_id: str          # Name für Pool, ESP, Bootloader: /dev/disk/by-id/…, ersatzweise by-path/… oder /dev/vda
    path: str           # /dev/sda, /dev/nvme0n1
    size: int           # Bytes
    model: str
    rotational: bool
    in_use: list = field(default_factory=list)    # Partitionstabelle, Dateisysteme, ZFS
    mounted: list = field(default_factory=list)   # eingehängte Partitionen (z. B. Installationsmedium)
    kind: str = BY_ID   # BY_ID, BY_PATH oder KERNEL


def partition(name, number):
    """Partition <number> der Platte <name>: by-id/by-path mit -part<n>,
    Kernelnamen wie der Kernel sie zählt (/dev/vda1, /dev/nvme0n1p1)."""
    if name.startswith("/dev/disk/"):
        return f"{name}-part{number}"
    return f"{name}{'p' if name[-1].isdigit() else ''}{number}"


def rank(name):
    """Bevorzugter Name einer Platte (kleiner = besser): by-id vor by-path vor
    Kernelname; innerhalb von by-id nicht wwn-/eui-, innerhalb von by-path nicht virtio-pci-."""
    short = name.rsplit("/", 1)[1]
    if name.startswith("/dev/disk/by-id/"):
        return (0, 1 if short.startswith(("wwn-", "nvme-eui.", "nvme-nvme.")) else 0)
    if name.startswith("/dev/disk/by-path/"):
        return (1, 1 if short.startswith("virtio-") else 0)
    return (2, 0)


def canonical(name, disks):
    """Name aus der Antwortdatei → Name in disks. Unbekannte Namen (z. B.
    /dev/vda, ein anderer by-path-Name) über das echte Gerät auf den
    bevorzugten Namen derselben Platte; sonst unverändert."""
    if name in disks:
        return name
    real = os.path.realpath(name)
    names = [n for n, d in disks.items() if d.path == real]
    return min(names, key=lambda n: (rank(n), n)) if names else name


def discover():
    """{Name: Disk} aller ganzen Platten. Eine Platte hat meist mehrere by-id-
    Namen (ata-…, wwn-…); jeder gilt, Disk.path ist das echte Gerät. Platten
    ohne by-id (virtio-blk ohne Seriennummer) über /dev/disk/by-path, ohne
    auch das über den Kernelnamen (Disk.kind)."""
    # Flache Liste: lsblk -J verschachtelt nur mit der Spalte NAME; die
    # Zuordnung zur Platte läuft über PKNAME (auch über LVM, LUKS, md)
    result = subprocess.run(
        ["lsblk", "-J", "-b", "-o", "KNAME,PKNAME,PATH,SIZE,MODEL,ROTA,RO,TYPE,FSTYPE,LABEL,PTTYPE,MOUNTPOINTS"],
        capture_output=True, text=True, check=True)
    return _from_lsblk(json.loads(result.stdout)["blockdevices"], _links("by-id"), _pool_members(),
                       _links("by-path"))


def _links(kind):
    directory = Path("/dev/disk") / kind
    links = {}
    for link in sorted(directory.iterdir()) if directory.is_dir() else []:
        if "-part" not in link.name:
            links[str(link)] = os.path.realpath(link)
    return links


def _pool_members():
    """Geräte in importierten Pools (z. B. eines laufenden Systems): {Gerät: Pool}."""
    try:
        result = subprocess.run(["zpool", "list", "-v", "-P", "-H", "-o", "name"],
                                capture_output=True, text=True, check=False)
    except FileNotFoundError:
        return {}
    members, pool = {}, None
    for line in result.stdout.splitlines():
        if not line.startswith("\t"):
            pool = line.split()[0] if line.strip() else pool
        elif line.strip().startswith("/dev/"):
            members[os.path.realpath(line.split()[0])] = pool
    return members


def _from_lsblk(entries, links, pool_members, path_links=None):
    by_kname = {e["kname"]: e for e in entries}

    def disk_of(entry):
        # Über PKNAME bis zur Platte hinauf
        while entry and entry["type"] != "disk":
            entry = by_kname.get(entry.get("pkname"))
        return entry

    usage = {}
    for entry in entries:
        root = disk_of(entry)
        if root is None:
            continue
        in_use, mounted = usage.setdefault(root["path"], ([], []))
        if entry is root and entry.get("pttype"):
            in_use.append(f"Partitionstabelle {entry['pttype']}")
        if entry.get("fstype"):
            # LABEL ist bei zfs_member der Pool-Name, sonst das Dateisystem-Label
            label = f" „{entry['label']}“" if entry.get("label") else ""
            in_use.append(f"{entry['path']}: {entry['fstype']}{label}")
        mounted += [m for m in entry.get("mountpoints") or [] if m]
        pool = pool_members.get(entry["path"])
        if pool:
            mounted.append(f"ZFS-Pool {pool} (importiert)")

    disks = {}
    paths = {e["path"]: e for e in entries
             if e["type"] == "disk" and not VIRTUAL.match(e["kname"]) and not e.get("ro")
             and int(e.get("size") or 0) > 0}

    def add(name, target, kind):
        device = paths[target]
        in_use, mounted = usage.get(target, ([], []))
        disks[name] = Disk(name, target, int(device["size"]), (device.get("model") or "").strip(),
                           bool(device.get("rota")), list(in_use), list(mounted), kind)

    for name, target in links.items():
        if target in paths:
            add(name, target, BY_ID)
    named = {d.path for d in disks.values()}
    for name, target in (path_links or {}).items():
        if target in paths and target not in named:
            add(name, target, BY_PATH)
    named = {d.path for d in disks.values()}
    for target in paths:
        if target not in named:
            add(target, target, KERNEL)
    return disks


def human(size):
    for unit in ("B", "KB", "MB", "GB", "TB", "PB"):
        if size < 1000 or unit == "PB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1000
