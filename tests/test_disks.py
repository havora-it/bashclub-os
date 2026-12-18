"""Platten ohne /dev/disk/by-id (bashclub-os#48): virtio-blk ohne Seriennummer,
wie netcup sie anhängt. Ersatz by-path, sonst der Kernelname, überall gleich."""

import shlex

from bashclub_install import wizard
from bashclub_install.config import check
from bashclub_install.disks import BY_ID, BY_PATH, KERNEL, Disk, _from_lsblk, canonical, partition
from bashclub_install.plan import build

PCI_A = "/dev/disk/by-path/pci-0000:00:05.0"
PCI_B = "/dev/disk/by-path/pci-0000:00:06.0"
GB = 10**9


def entry(kname, size=20 * GB, kind="disk", pkname=None, **kw):
    return {"kname": kname, "pkname": pkname, "path": f"/dev/{kname}", "size": size, "model": None,
            "rota": False, "ro": False, "type": kind, "fstype": None, "label": None, "pttype": None,
            "mountpoints": [], **kw}


def test_virtio_without_serial_by_path():
    entries = [entry("vda"), entry("vdb"), entry("zram0", 4 * GB), entry("sr0", 1 * GB, kind="rom"),
               entry("sda", 32 * GB), entry("sda1", 32 * GB, kind="part", pkname="sda", mountpoints=["/run/live/medium"])]
    path_links = {PCI_A: "/dev/vda", "/dev/disk/by-path/virtio-pci-0000:00:05.0": "/dev/vda", PCI_B: "/dev/vdb",
                  "/dev/disk/by-path/pci-0000:00:1d.0-usb-0:1:1.0-scsi-0:0:0:0": "/dev/sda"}
    disks = _from_lsblk(entries, {"/dev/disk/by-id/usb-Stick": "/dev/sda"}, {}, path_links)
    # USB-Stick hat by-id: kein by-path-Name zusätzlich; zram und CD gar nicht
    assert sorted(disks) == sorted([PCI_A, "/dev/disk/by-path/virtio-pci-0000:00:05.0", PCI_B,
                                    "/dev/disk/by-id/usb-Stick"])
    assert disks[PCI_A].kind == BY_PATH and disks[PCI_A].path == "/dev/vda"
    assert disks["/dev/disk/by-id/usb-Stick"].kind == BY_ID
    # Assistent: eine Zeile je Platte, pci- vor virtio-pci-
    assert list(wizard.physical_disks(disks)) == ["/dev/disk/by-id/usb-Stick", PCI_A, PCI_B]


def test_without_by_path_kernel_name():
    disks = _from_lsblk([entry("vda"), entry("nvme0n1"), entry("vdb", ro=True), entry("vdc", 0)], {}, {})
    assert sorted(disks) == ["/dev/nvme0n1", "/dev/vda"]          # schreibgeschützt, leer: nicht
    assert disks["/dev/vda"].kind == KERNEL
    assert "Kernelname" in wizard._label("/dev/vda", disks["/dev/vda"])


def test_partition_names():
    assert partition("/dev/disk/by-id/ata-X", 1) == "/dev/disk/by-id/ata-X-part1"
    assert partition(PCI_A, 2) == f"{PCI_A}-part2"
    assert partition("/dev/vda", 1) == "/dev/vda1"
    assert partition("/dev/nvme0n1", 2) == "/dev/nvme0n1p2"
    assert partition("/dev/mmcblk0", 1) == "/dev/mmcblk0p1"


def virtio(kind=BY_PATH):
    names = [PCI_A, PCI_B] if kind == BY_PATH else ["/dev/vda", "/dev/vdb"]
    return {n: Disk(n, f"/dev/vd{c}", 20 * GB, "", False, kind=kind) for n, c in zip(names, "ab")}


def answer(*names):
    return {"version": 1, "ssh_authorized_keys": ["ssh-ed25519 AAAAtest test"],
            "updates": {"auto": True, "reboot": "window"},
            "pools": [{"name": "rpool", "boot": True, "layout": "mirror" if len(names) > 1 else "single",
                       "disks": list(names)}]}


def test_kernel_names_in_answer_file_become_by_path():
    """Antwortdatei mit /dev/vda (so kennt man die Platte beim VPS): Pool, ESP
    und Bootloader nutzen den by-path-Namen."""
    disks = virtio()
    cfg, findings = check(answer("/dev/vda", "/dev/vdb"), disks)
    assert not [f for f in findings if f.level == "FEHLER"], findings
    assert cfg["pools"][0]["disks"] == [PCI_A, PCI_B]
    assert any("/dev/vda wird als" in f.message for f in findings)
    assert any("keine Seriennummer" in f.message for f in findings)
    cmds = [shlex.join(s.argv) for s in build(cfg, disks) if s.argv]
    assert f"mkfs.vfat -F 32 -n ESP {PCI_A}-part1" in cmds
    create = next(c for c in cmds if c.startswith("zpool create"))
    assert create.endswith(f"rpool mirror {PCI_A}-part2 {PCI_B}-part2")


def test_kernel_names_only():
    disks = virtio(KERNEL)
    cfg, findings = check(answer("/dev/vda", "/dev/vdb"), disks)
    assert not [f for f in findings if f.level == "FEHLER"], findings
    assert any("Kernelname kann sich" in f.message for f in findings)
    cmds = [shlex.join(s.argv) for s in build(cfg, disks) if s.argv]
    assert "mkfs.vfat -F 32 -n ESP /dev/vdb1" in cmds
    assert next(c for c in cmds if c.startswith("zpool create")).endswith("rpool mirror /dev/vda2 /dev/vdb2")


def test_canonical():
    disks = {**virtio(), "/dev/disk/by-path/virtio-pci-0000:00:05.0": Disk(
        "/dev/disk/by-path/virtio-pci-0000:00:05.0", "/dev/vda", 20 * GB, "", False, kind=BY_PATH)}
    assert canonical("/dev/vda", disks) == PCI_A
    assert canonical(PCI_B, disks) == PCI_B
    assert canonical("/dev/disk/by-id/fehlt", disks) == "/dev/disk/by-id/fehlt"


def test_schema_accepts_by_path_and_kernel_names_not_partitions():
    disks = virtio()
    for name in (PCI_A, "/dev/vda"):
        _cfg, findings = check(answer(name), disks)
        assert not [f for f in findings if f.level == "FEHLER"], findings
    _cfg, findings = check(answer("/dev/disk/by-uuid/x"), disks)
    assert any(f.level == "FEHLER" and "does not match" in f.message for f in findings)
