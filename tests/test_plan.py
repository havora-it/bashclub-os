import shlex

from bashclub_install.config import check
from bashclub_install.plan import build, vdevs


def commands(config, disks):
    cfg, findings = check(config, disks)
    assert not [f for f in findings if f.level == "FEHLER"], findings
    return [shlex.join(s.argv) for s in build(cfg, disks) if s.argv]


def test_vdevs():
    assert vdevs("single", ["a"]) == ["a"]
    assert vdevs("mirror", ["a", "b"]) == ["mirror", "a", "b"]
    assert vdevs("raid10", ["a", "b", "c", "d"]) == ["mirror", "a", "b", "mirror", "c", "d"]
    assert vdevs("raid10", list("abcdef"), 3) == ["mirror", "a", "b", "c", "mirror", "d", "e", "f"]
    assert vdevs("raidz2", list("abcd")) == ["raidz2", "a", "b", "c", "d"]


def test_boot_pool_esp_on_every_disk(config, disks):
    cmds = commands(config, disks)
    for name in ("nvme-A", "nvme-B"):
        assert any(c.startswith("sgdisk -n 1:1M:+2G -t 1:EF00") and c.endswith(f"/dev/disk/by-id/{name}") and
                   "-A 1:set:2" in c for c in cmds)
        assert f"mkfs.vfat -F 32 -n ESP /dev/disk/by-id/{name}-part1" in cmds
    create = next(c for c in cmds if c.startswith("zpool create") and " rpool " in c)
    assert create.endswith("rpool mirror /dev/disk/by-id/nvme-A-part2 /dev/disk/by-id/nvme-B-part2")
    assert "-O compression=zstd" in create and "-o ashift=12" in create and "-R /mnt" in create
    assert "zpool set bootfs=rpool/ROOT/debian rpool" in cmds


def test_data_pool_whole_disks(config, disks):
    cmds = commands(config, disks)
    create = next(c for c in cmds if " tank " in c)
    assert "-O mountpoint=/tank" in create and create.endswith("/dev/disk/by-id/ata-HDD6")
    assert "tank raidz2 /dev/disk/by-id/ata-HDD1" in create
    assert not any("sgdisk" in c and "HDD" in c for c in cmds)


def test_uefi_only_without_bios_flag(config, disks):
    config["firmware"] = "uefi"
    assert not any("-A 1:set:2" in c for c in commands(config, disks))


def test_wipe_only_used_disks(config, disks):
    config["wipe"] = True
    config["pools"][1]["disks"][0] = "/dev/disk/by-id/ata-Alt"
    cmds = commands(config, disks)
    assert "wipefs -a /dev/disk/by-id/ata-Alt" in cmds
    assert not any(c.startswith("wipefs") and "nvme" in c for c in cmds)


def test_shared_datasets_outside_boot_environments(config, disks):
    """/home, /root, /var/log und Container liegen außerhalb der BEs; Eltern
    vor Kindern, /var und /var/lib hängen nichts selbst ein."""
    cmds = commands(config, disks)
    shared = [c for c in cmds if c.startswith("zfs create") and "/ROOT" not in c]
    assert shared == [
        "zfs create -o mountpoint=/home rpool/home",
        "zfs create -o mountpoint=/root rpool/home/root",
        "zfs create -o canmount=off -o mountpoint=/var rpool/var",
        "zfs create -o mountpoint=/var/log rpool/var/log",
        "zfs create -o canmount=off -o mountpoint=/var/lib rpool/var/lib",
        "zfs create -o mountpoint=/var/lib/containers rpool/var/lib/containers",
    ]
    assert cmds.index("zfs mount rpool/ROOT/debian") < cmds.index(shared[0]) and "chmod 700 /mnt/root" in cmds


def test_data_pool_takes_over_shared_mountpoint(config, disks):
    config["pools"][1]["mountpoint"] = "/home"
    cmds = commands(config, disks)
    assert "zfs create -o mountpoint=/home rpool/home" not in cmds
    assert "zfs create -o mountpoint=/root rpool/home/root" in cmds
