import pytest

from bashclub_install import config as config_mod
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
         "type": "part", "fstype": "zfs_member", "label": "rpool", "pttype": "gpt", "mountpoints": []},
    ]
    links = {"/dev/disk/by-id/a": "/dev/sda", "/dev/disk/by-id/b": "/dev/sdb", "/dev/disk/by-id/c": "/dev/sdc"}
    disks = _from_lsblk(entries, links, {"/dev/sdc1": "rpool"})
    assert disks["/dev/disk/by-id/a"].mounted == ["/"]
    assert disks["/dev/disk/by-id/b"].mounted == ["/home"]           # über LUKS hinweg
    assert disks["/dev/disk/by-id/c"].mounted == ["ZFS-Pool rpool (importiert)"]


def test_lsblk_shows_pool_name_of_unimported_pool():
    """Nicht importierter Pool (z. B. ein altes Proxmox): Name sichtbar, nicht als eingehängt."""
    from bashclub_install.disks import _from_lsblk
    entries = [
        {"kname": "nvme0n1", "pkname": None, "path": "/dev/nvme0n1", "size": 10, "model": "M", "rota": False,
         "type": "disk", "fstype": None, "label": None, "pttype": "gpt", "mountpoints": []},
        {"kname": "nvme0n1p2", "pkname": "nvme0n1", "path": "/dev/nvme0n1p2", "size": 1, "model": None,
         "rota": False, "type": "part", "fstype": "vfat", "label": None, "pttype": "gpt", "mountpoints": []},
        {"kname": "nvme0n1p3", "pkname": "nvme0n1", "path": "/dev/nvme0n1p3", "size": 9, "model": None,
         "rota": False, "type": "part", "fstype": "zfs_member", "label": "rpool", "pttype": "gpt", "mountpoints": []},
    ]
    disk = _from_lsblk(entries, {"/dev/disk/by-id/n": "/dev/nvme0n1"}, {})["/dev/disk/by-id/n"]
    assert disk.mounted == []
    assert disk.in_use == ["Partitionstabelle gpt", "/dev/nvme0n1p2: vfat", "/dev/nvme0n1p3: zfs_member „rpool“"]


def test_sources_components_and_bashclub_channel(config, disks):
    from bashclub_install import install
    cfg, _ = config_mod.check(config, disks)
    assert cfg["components"] == ["main", "non-free-firmware"]
    assert cfg["bashclub_repo"] == {"enabled": True, "url": "https://apt.bashclub.org", "channel": "testing"}
    files = install.sources(cfg)
    assert "Components: main non-free-firmware" in files["debian.sources"]
    assert "Suites: trixie-security" in files["debian.sources"]
    bashclub = files["bashclub.sources"]
    assert "URIs: https://apt.bashclub.org/testing/\nSuites: trixie\nComponents: main\n" in bashclub
    assert "Signed-By: /usr/share/keyrings/bashclub-archive-keyring.gpg" in bashclub
    cfg["bashclub_repo"].update(channel="release")
    assert "apt.bashclub.org/release/" in install.sources(cfg)["bashclub.sources"]
    cfg["bashclub_repo"]["enabled"] = False
    assert "bashclub.sources" not in install.sources(cfg)


def test_iso_channel_from_file(config, disks, tmp_path, monkeypatch):
    channel = tmp_path / "channel"
    channel.write_text("release\n")
    monkeypatch.setattr(config_mod, "CHANNEL_FILE", channel)
    cfg, _ = config_mod.check(config, disks)
    assert cfg["bashclub_repo"]["channel"] == "release"
    config["bashclub_repo"] = {"channel": "testing"}         # Antwortdatei übersteuert
    assert config_mod.check(config, disks)[0]["bashclub_repo"]["channel"] == "testing"


def test_microcode_by_cpu():
    from bashclub_install.install import microcode
    assert microcode("vendor_id : AuthenticAMD", ["main", "non-free-firmware"]) == ["amd64-microcode"]
    assert microcode("vendor_id : GenuineIntel", ["main", "non-free-firmware"]) == ["intel-microcode"]
    assert microcode("vendor_id : GenuineIntel", ["main"]) == []


def test_bashclub_keyring_is_the_known_key():
    from bashclub_install import install
    data = install.KEYRING_SOURCE.read_bytes()
    assert data[:1] == b"\x99"                                # binärer OpenPGP-Schlüssel (dearmored)


def test_access_needed(config, disks):
    config["ssh_authorized_keys"] = []
    _, findings = check(config, disks)
    assert any("kein Zugang" in f.message for f in findings if f.level == ERROR)
    config["users"] = [{"name": "admin", "password_hash": "$6$x$y"}]
    cfg, findings = check(config, disks)
    assert not [f for f in findings if f.level == ERROR]
    assert cfg["users"][0] == {"name": "admin", "password_hash": "$6$x$y", "sudo": True, "ssh_authorized_keys": []}
    config["users"] = [{"name": "root", "password_hash": "$6$x$y"}]
    assert any("root ist kein" in f.message for f in check(config, disks)[1])


def test_sshd_password_only_without_keys(config, disks):
    from bashclub_install.install import sshd_config
    config["ssh_authorized_keys"] = []
    config["users"] = [{"name": "admin", "password_hash": "$6$x$y"}]
    cfg, _ = check(config, disks)
    text = sshd_config(cfg)
    assert "PasswordAuthentication yes" in text and "PermitRootLogin prohibit-password" in text
    cfg["users"][0]["ssh_authorized_keys"] = ["ssh-ed25519 AAAA k"]
    assert "PasswordAuthentication no" in sshd_config(cfg)


def test_network_values_checked(config, disks):
    config["network"] = {"dhcp": False, "address": "192.168.1.5", "gateway": "192.168.1.300", "dns": ["x"]}
    _, findings = check(config, disks)
    assert len([f for f in findings if f.level == ERROR and f.path == "network"]) == 3


def test_networkd_by_mac_or_all(config, disks):
    from bashclub_install.install import networkd
    cfg, _ = check(config, disks)
    assert networkd(cfg["network"]) == "[Match]\nName=en*\n\n[Network]\nDHCP=yes\n"
    net = {"dhcp": False, "mac": "52:54:00:aa:bb:cc", "address": "10.0.0.5/24", "gateway": "", "dns": ["9.9.9.9"]}
    assert networkd(net) == "[Match]\nMACAddress=52:54:00:aa:bb:cc\n\n[Network]\nAddress=10.0.0.5/24\nDNS=9.9.9.9\n"


def test_firmware_for_loaded_drivers(tmp_path):
    import subprocess
    from bashclub_install.install import firmware
    modules = tmp_path / "modules"
    modules.write_text("r8169 118784 0 - Live 0x0\namdgpu 1 0 - Live 0x0\nzfs 1 0 - Live 0x0\n")
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        out = {"r8169": "rtl_nic/rtl8168h-2.fw\nrtl_nic/rtl8125b-2.fw\n", "amdgpu": "amdgpu/green_sardine_dmcub.bin\n"}
        if argv[0] == "modinfo":
            return subprocess.CompletedProcess(argv, 0, out.get(argv[-1], ""), "")
        return subprocess.CompletedProcess(argv, 1, (
            "firmware-realtek: /usr/lib/firmware/rtl_nic/rtl8168h-2.fw\n"
            "firmware-realtek: /usr/lib/firmware/rtl_nic/rtl8125b-2.fw\n"
            "firmware-amd-graphics, firmware-misc-nonfree: /usr/lib/firmware/amdgpu/green_sardine_dmcub.bin\n"
            "linux-image-6.12.113+deb13-amd64: /usr/lib/firmware/x\n"), "dpkg-query: no path found")

    assert firmware(["main", "non-free-firmware"], run, modules) == [
        "firmware-amd-graphics", "firmware-misc-nonfree", "firmware-realtek"]
    assert "*/firmware/rtl_nic/rtl8168h-2.fw*" in calls[-1]
    assert firmware(["main"], run, modules) == []
