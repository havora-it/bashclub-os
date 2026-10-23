import pytest

from bashclub_install.config import ERROR, WARNING, check
from conftest import TB, disk, ids


def errors(findings, level=ERROR):
    return [str(f) for f in findings if f.level == level]


def test_valid_with_defaults(config, disks):
    cfg, findings = check(config, disks)
    assert findings == []
    assert cfg["hostname"] == "debian" and cfg["suite"] == "trixie" and cfg["esp_size"] == "2G"
    assert cfg["pools"][1]["mountpoint"] == "/tank" and cfg["pools"][0]["ashift"] == 12


def test_exactly_one_boot_pool(config, disks):
    config["pools"][1]["boot"] = True
    config["pools"][1]["layout"] = "mirror"
    assert any("genau ein Pool" in e for e in errors(check(config, disks)[1]))


@pytest.mark.parametrize("layout", ["raidz1", "raidz2", "raidz3"])
def test_raidz_not_for_boot(config, disks, layout):
    config["pools"][0]["layout"] = layout
    config["pools"][0]["disks"] = ids(*(f"ata-HDD{i}" for i in range(1, 6)))
    config["pools"].pop()
    assert any("taugt nicht für den Boot-Pool" in e for e in errors(check(config, disks)[1]))


@pytest.mark.parametrize("layout,count,ok", [
    ("single", 1, True), ("single", 2, False), ("mirror", 1, False), ("mirror", 3, True),
    ("raidz1", 2, False), ("raidz1", 3, True), ("raidz2", 3, False), ("raidz2", 4, True),
    ("raidz3", 4, False), ("raidz3", 5, True), ("raid10", 2, False), ("raid10", 4, True), ("raid10", 5, False),
])
def test_disk_counts(config, disks, layout, count, ok):
    config["pools"][1]["layout"] = layout
    config["pools"][1]["disks"] = ids(*(f"ata-HDD{i}" for i in range(1, count + 1)))
    assert (errors(check(config, disks)[1]) == []) == ok


def test_raid10_width(config, disks):
    config["pools"][1].update(layout="raid10", width=3)
    assert errors(check(config, disks)[1]) == []        # 6 Platten = 2 × 3er-Mirror
    config["pools"][1]["disks"] = config["pools"][1]["disks"][:4]
    assert any("Vielfaches von 3" in e for e in errors(check(config, disks)[1]))


def test_same_disk_under_two_names(config, disks):
    # wwn-Name derselben Platte wie nvme-A
    disks["/dev/disk/by-id/wwn-0xA"] = disk("wwn-0xA", 2 * TB, path="/dev/nvme-A")
    config["pools"][1]["disks"][0] = "/dev/disk/by-id/wwn-0xA"
    assert any("steckt schon in Pool rpool" in e for e in errors(check(config, disks)[1]))


def test_missing_mounted_and_used_disks(config, disks):
    config["pools"][1]["disks"][:3] = ids("ata-Fehlt", "usb-Stick", "ata-Alt")
    found = errors(check(config, disks)[1])
    assert any("nicht gefunden" in e for e in found)
    assert any("in Benutzung (/run/live/medium)" in e for e in found)
    assert any("löschen nur mit wipe: true" in e for e in found)
    config["wipe"] = True
    found = errors(check(config, disks)[1])
    assert not any("löschen nur mit" in e for e in found)
    assert any("in Benutzung" in e for e in found)        # das Medium bleibt tabu


def test_size_warning(config, disks):
    disks["/dev/disk/by-id/ata-HDD6"].size = 4 * TB
    assert any("unterschiedlich groß" in w for w in errors(check(config, disks)[1], WARNING))


def test_schema_errors(disks):
    cfg, findings = check({"version": 1, "ssh_authorized_keys": ["ssh-ed25519 x"],
                           "pools": [{"name": "rpool", "layout": "raid5", "disks": ["/dev/sda"]}]}, disks)
    assert cfg is None and len(findings) == 2


def test_lsblk_flat_list_and_pools():
    """Flache lsblk-Liste (wie auf der VM): Mountpoint der Partition gehört zur Platte."""
    from bashclub_install.disks import _from_lsblk
    entries = [
        {"kname": "sda", "pkname": None, "path": "/dev/sda", "size": 10, "model": "Q", "rota": True,
         "type": "disk", "fstype": None, "pttype": "gpt", "mountpoints": []},
        {"kname": "sda1", "pkname": "sda", "path": "/dev/sda1", "size": 9, "model": None, "rota": True,
         "type": "part", "fstype": "ext4", "pttype": "gpt", "mountpoints": ["/"]},
        {"kname": "sdb", "pkname": None, "path": "/dev/sdb", "size": 10, "model": "Q", "rota": True,
         "type": "disk", "fstype": None, "pttype": "gpt", "mountpoints": []},
        {"kname": "sdb2", "pkname": "sdb", "path": "/dev/sdb2", "size": 9, "model": None, "rota": True,
         "type": "part", "fstype": "crypto_LUKS", "pttype": "gpt", "mountpoints": []},
        {"kname": "dm-0", "pkname": "sdb2", "path": "/dev/mapper/home", "size": 9, "model": None,
         "rota": True, "type": "crypt", "fstype": "ext4", "pttype": None, "mountpoints": ["/home"]},
        {"kname": "sdc", "pkname": None, "path": "/dev/sdc", "size": 10, "model": "Q", "rota": True,
         "type": "disk", "fstype": None, "pttype": "gpt", "mountpoints": []},
        {"kname": "sdc1", "pkname": "sdc", "path": "/dev/sdc1", "size": 9, "model": None, "rota": True,
         "type": "part", "fstype": "zfs_member", "pttype": "gpt", "mountpoints": []},
    ]
    links = {"/dev/disk/by-id/a": "/dev/sda", "/dev/disk/by-id/b": "/dev/sdb", "/dev/disk/by-id/c": "/dev/sdc"}
    disks = _from_lsblk(entries, links, {"/dev/sdc1": "rpool"})
    assert disks["/dev/disk/by-id/a"].mounted == ["/"]
    assert disks["/dev/disk/by-id/b"].mounted == ["/home"]           # über LUKS hinweg
    assert disks["/dev/disk/by-id/c"].mounted == ["ZFS-Pool rpool (importiert)"]
