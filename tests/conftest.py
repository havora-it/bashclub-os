import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bashclub_install.disks import Disk  # noqa: E402

TB = 10**12


def disk(name, size=TB, path=None, **kw):
    return Disk(f"/dev/disk/by-id/{name}", path or f"/dev/{name}", size, kw.pop("model", "Test"), False, **kw)


@pytest.fixture
def disks():
    """Zwei NVMe (Boot), sechs HDD (Daten), ein USB-Stick (Installationsmedium)."""
    found = [disk("nvme-A", 2 * TB), disk("nvme-B", 2 * TB)]
    found += [disk(f"ata-HDD{i}", 8 * TB) for i in range(1, 7)]
    found.append(disk("usb-Stick", 32 * 10**9, mounted=["/run/live/medium"], in_use=["iso9660"]))
    found.append(disk("ata-Alt", 4 * TB, in_use=["Partitionstabelle gpt", "/dev/ata-Alt1: zfs_member"]))
    return {d.by_id: d for d in found}


def ids(*names):
    return [f"/dev/disk/by-id/{n}" for n in names]


@pytest.fixture
def config():
    return {"version": 1, "ssh_authorized_keys": ["ssh-ed25519 AAAAtest test"],
            "updates": {"auto": True, "reboot": "window"}, "pools": [
        {"name": "rpool", "boot": True, "layout": "mirror", "disks": ids("nvme-A", "nvme-B")},
        {"name": "tank", "layout": "raidz2", "disks": ids(*(f"ata-HDD{i}" for i in range(1, 7)))},
    ]}
