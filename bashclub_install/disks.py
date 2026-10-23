"""Platten des Rechners: Größe, Modell, Belegung (nur lesen)."""

import json
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Disk:
    by_id: str          # /dev/disk/by-id/…
    path: str           # /dev/sda, /dev/nvme0n1
    size: int           # Bytes
    model: str
    rotational: bool
    in_use: list = field(default_factory=list)    # Partitionstabelle, Dateisysteme, ZFS
    mounted: list = field(default_factory=list)   # eingehängte Partitionen (z. B. Installationsmedium)


def discover():
    """{by-id: Disk} aller ganzen Platten. Eine Platte hat meist mehrere Namen
    (ata-…, wwn-…); jeder gilt, Disk.path ist das echte Gerät."""
    # Flache Liste: lsblk -J verschachtelt nur mit der Spalte NAME; die
    # Zuordnung zur Platte läuft über PKNAME (auch über LVM, LUKS, md)
    result = subprocess.run(
        ["lsblk", "-J", "-b", "-o", "KNAME,PKNAME,PATH,SIZE,MODEL,ROTA,TYPE,FSTYPE,LABEL,PTTYPE,MOUNTPOINTS"],
        capture_output=True, text=True, check=True)
    return _from_lsblk(json.loads(result.stdout)["blockdevices"], _by_id_links(), _pool_members())


def _by_id_links():
    by_id_dir = Path("/dev/disk/by-id")
    links = {}
    for link in sorted(by_id_dir.iterdir()) if by_id_dir.is_dir() else []:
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


def _from_lsblk(entries, links, pool_members):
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
    paths = {e["path"]: e for e in entries if e["type"] == "disk"}
    for name, target in links.items():
        device = paths.get(target)
        if device is None:
            continue
        in_use, mounted = usage.get(target, ([], []))
        disks[name] = Disk(name, target, int(device["size"]), (device.get("model") or "").strip(),
                           bool(device.get("rota")), list(in_use), list(mounted))
    return disks


def human(size):
    for unit in ("B", "KB", "MB", "GB", "TB", "PB"):
        if size < 1000 or unit == "PB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1000
