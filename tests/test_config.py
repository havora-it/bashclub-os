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


def test_domain_optional(config, disks):
    # Ohne domain wie bisher: nur der Kurzname in /etc/hosts
    from bashclub_install.install import hosts
    cfg, findings = check(config, disks)
    assert findings == [] and "domain" not in cfg
    assert "127.0.1.1 debian\n" in hosts(cfg)
    config["domain"] = ""
    assert "127.0.1.1 debian\n" in hosts(check(config, disks)[0])


def test_domain_in_hosts(config, disks):
    from bashclub_install.install import hosts
    config.update(hostname="srv1", domain="firma.de")
    cfg, findings = check(config, disks)
    assert findings == [] and (cfg["hostname"], cfg["domain"]) == ("srv1", "firma.de")
    assert hosts(cfg) == ("127.0.0.1 localhost\n127.0.1.1 srv1.firma.de srv1\n"
                          "::1 localhost ip6-localhost ip6-loopback\n")


def test_hostname_with_domain_split(config, disks):
    config["hostname"] = "srv1.firma.de."
    cfg, findings = check(config, disks)
    assert findings == [] and (cfg["hostname"], cfg["domain"]) == ("srv1", "firma.de")
    config["domain"] = "firma.de"                                     # gleiche Domain daneben: in Ordnung
    assert check(config, disks)[1] == []
    config["domain"] = "andere.de"
    assert any("passt nicht zu domain andere.de" in e for e in errors(check(config, disks)[1]))


def test_hostname_with_domain_beats_defaults_d(config, disks, tmp_path):
    (tmp_path / "10-produkt.yaml").write_text("hostname: server\ndomain: example.org\n")
    assert check(config, disks, defaults_dir=tmp_path)[0]["domain"] == "example.org"
    config["hostname"] = "srv1.firma.de"
    cfg = check(config, disks, defaults_dir=tmp_path)[0]
    assert (cfg["hostname"], cfg["domain"]) == ("srv1", "firma.de")


@pytest.mark.parametrize("domain", ["Firma.de", "firma..de", "-firma.de", "firma.de-", "10.0", "firma_x.de",
                                    "a" * 64 + ".de"])
def test_domain_invalid(config, disks, domain):
    config["domain"] = domain
    cfg, findings = check(config, disks)
    assert cfg is None and findings[0].path == "domain"


def test_fqdn_too_long(config, disks):
    config.update(hostname="h" * 63, domain=".".join(["d" * 60] * 4) + ".de")
    assert any("länger als 253" in e for e in errors(check(config, disks)[1]))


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
                           "pools": [{"name": "rpool", "layout": "raid5", "disks": ["/dev/disk/by-uuid/x"]}]}, disks)
    # Plattenname (by-uuid) ungültig, raid5 unbekannt, updates fehlt (Pflicht, auch in Antwortdateien)
    assert cfg is None and len(findings) == 3
    assert any("'updates' is a required property" in f.message for f in findings)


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


def test_guest_tools_by_hypervisor():
    import subprocess
    from bashclub_install.install import guest_tools

    def detect(virt):
        def run(argv, **kwargs):
            assert argv == ["systemd-detect-virt", "--vm"]
            # systemd-detect-virt: „none“ mit Rückgabe 1 auf Hardware
            return subprocess.CompletedProcess(argv, 0 if virt != "none" else 1, stdout=virt + "\n")
        return run

    assert guest_tools(detect("vmware")) == ["open-vm-tools"]
    assert guest_tools(detect("microsoft")) == ["hyperv-daemons"]
    # KVM/QEMU: qemu-guest-agent kommt über das Metapaket, nicht hier
    assert guest_tools(detect("kvm")) == [] and guest_tools(detect("qemu")) == []
    assert guest_tools(detect("none")) == []

    def missing(argv, **kwargs):
        raise FileNotFoundError(argv[0])
    assert guest_tools(missing) == []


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


def test_keyfile_for_network_manager(config, disks):
    from bashclub_install.network import keyfile, wpa_psk
    cfg, _ = check(config, disks)
    assert keyfile(cfg["network"]) is None                         # DHCP überall: Standard von NetworkManager
    net = {"dhcp": False, "mac": "52:54:00:aa:bb:cc", "address": "10.0.0.5/24", "gateway": "10.0.0.1",
           "dns": ["9.9.9.9", "1.1.1.1"]}
    text = keyfile(net)
    assert "[ethernet]\nmac-address=52:54:00:aa:bb:cc\n" in text
    assert "[ipv4]\nmethod=manual\naddress1=10.0.0.5/24,10.0.0.1\ndns=9.9.9.9;1.1.1.1;\n" in text
    assert "[ipv6]\nmethod=auto\n" in text
    psk = wpa_psk("Heim", "geheimwlan")
    text = keyfile({"dhcp": True, "mac": "aa:bb:cc:dd:ee:ff", "dns": [], "wifi": {"ssid": "Heim", "psk": psk}})
    assert "type=wifi" in text and "ssid=Heim" in text and f"psk={psk}" in text and "geheimwlan" not in text
    assert "[ipv4]\nmethod=auto" in text


def test_wpa_psk_like_wpa_passphrase():
    from bashclub_install.network import wpa_psk
    # Testvektor aus IEEE 802.11i (Anhang H.4): „password“, SSID „IEEE“
    assert wpa_psk("IEEE", "password") == "f42c6fc52df0ebef9ebb4b90b38a5f902e83fe1b135a70e23aed762e9710a12e"


def test_console_font_by_resolution(tmp_path):
    from bashclub_install import console
    fb = tmp_path / "virtual_size"
    for size, args, fontsize in (("1024,768", ["Uni2-Terminus20x10.psf.gz"], "10x20"),
                                 ("1920,1080", ["Uni2-Terminus32x16.psf.gz"], "16x32"),
                                 ("3840,2160", ["Uni2-Terminus32x16.psf.gz", "-d"], "16x32"),
                                 ("800,600", ["Uni2-Terminus16x8.psf.gz"], "8x16")):
        fb.write_text(size + "\n")
        assert [a.rsplit("/", 1)[-1] for a in console.setfont_args(fb)] == args, size
        assert console.fontsize(fb) == fontsize
    assert console.fontsize(tmp_path / "fehlt") == "8x16"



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


def test_motd_and_ssh_hint(tmp_path):
    import subprocess
    from bashclub_install import product
    from bashclub_install.system import motd
    files = motd()
    welcome = files["20-bashclub"]
    assert product.NAME in welcome and "nmtui" in welcome
    assert "Strg+X" in welcome and "Strg+P" not in welcome          # Power-Menü von ZBM
    import re
    plain = lambda text: re.sub(r"\x1b\[[0-9;]*m", "", text)
    out = plain(subprocess.run(["sh", "-c", welcome], capture_output=True, text=True).stdout)
    assert "Root auf ZFS" in out and f"{product.NAME} (" in out
    # Name der Marke aus dem Branding-Paket, Debian-Version aus os-release
    branded = welcome.replace("/usr/share/bashclub/branding.sh", str(tmp_path / "branding.sh"))
    (tmp_path / "branding.sh").write_text("BRAND_NAME='Havora Workspace'\n")
    out = plain(subprocess.run(["sh", "-c", branded], capture_output=True, text=True).stdout)
    assert "Havora Workspace (" in out and product.NAME not in out
    # SSH-Kasten nur, solange sshd Passwörter annimmt
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    sshd = bin_dir / "sshd"
    path = tmp_path / "50-bashclub-ssh"
    path.write_text(files["50-bashclub-ssh"])
    for setting, shown in (("passwordauthentication yes", True), ("passwordauthentication no", False)):
        sshd.write_text(f"#!/bin/sh\necho '{setting}'\n")
        sshd.chmod(0o755)
        out = subprocess.run(["sh", str(path)], capture_output=True, text=True,
                             env={"PATH": f"{bin_dir}:/usr/bin:/bin"}).stdout
        assert ("bashclub-ssh-keyonly" in out) == shown, setting


def test_motd_firmware_branch():
    from bashclub_install.system import motd
    welcome = motd()["20-bashclub"]
    tail = welcome.split('if [ "$fw" = BIOS ]; then')[1]
    bios, uefi = tail.split("\nelse\n")
    assert "Umschalt" in bios and "UEFI-Setup" not in bios and "Strg+X" not in bios
    assert "UEFI-Setup" in uefi and "Strg+X → Speichertest" in uefi and "Umschalt" not in uefi
    assert "Esc, dann Strg+X" in uefi                                # erst ins Menü, dann Tasten


def test_ssh_keyonly(config, disks, tmp_path):
    import subprocess
    from bashclub_install.install import sshd_config
    from bashclub_install.system import keyonly
    cfg, _ = check({**config, "ssh_authorized_keys": [], "users": [{"name": "admin", "password_hash": "$6$x"}]}, disks)
    script = tmp_path / "keyonly"
    script.write_text(keyonly())
    conf = tmp_path / "etc/ssh/sshd_config.d/50-bashclub-install.conf"
    conf.parent.mkdir(parents=True)
    conf.write_text(sshd_config(cfg))
    run = lambda *a: subprocess.run(["sh", str(script), *a], capture_output=True, text=True,
                                    env={"PATH": "/usr/bin:/bin", "BASHCLUB_ROOT": str(tmp_path)})
    # Ohne Schlüssel: verweigert, nichts geändert (sonst Aussperren)
    r = run()
    assert r.returncode == 1 and "ssh-copy-id" in r.stderr and "PasswordAuthentication yes" in conf.read_text()
    keys = tmp_path / "home/admin/.ssh/authorized_keys"
    keys.parent.mkdir(parents=True)
    keys.write_text("ssh-ed25519 AAAAtest admin\n")
    r = run()
    assert r.returncode == 0 and "abgeschaltet" in r.stdout
    text = conf.read_text()
    assert "PasswordAuthentication no" in text and "PasswordAuthentication yes" not in text
    assert "PermitRootLogin prohibit-password" in text
    assert run().stdout.startswith("Passwort-Anmeldung per SSH ist bereits")       # wiederholbar


def test_ssh_dropin_sorts_after_products(config, disks, tmp_path):
    """freehold-core#193: Die Datei des Installers sortiert hinter 00-0-havora.conf (sshd: erster Wert gilt)."""
    from bashclub_install import install
    name = install.SSHD_DROPIN.rsplit("/", 1)[1]
    assert sorted([name, "00-0-havora.conf", "00-havora.conf"], key=str.encode)[-1] == name


def test_ssh_keyonly_renames_old_dropin(tmp_path):
    """Bestehende Systeme (installiert bis 2026-12-19): 00-bashclub.conf wird zu 50-bashclub-install.conf."""
    import subprocess
    from bashclub_install.system import keyonly
    script = tmp_path / "keyonly"
    script.write_text(keyonly())
    d = tmp_path / "etc/ssh/sshd_config.d"
    d.mkdir(parents=True)
    (d / "00-bashclub.conf").write_text("# bashclub-install: x\nPasswordAuthentication yes\n")
    keys = tmp_path / "root/.ssh/authorized_keys"
    keys.parent.mkdir(parents=True)
    keys.write_text("ssh-ed25519 AAAAtest root\n")
    r = subprocess.run(["sh", str(script)], capture_output=True, text=True,
                       env={"PATH": "/usr/bin:/bin", "BASHCLUB_ROOT": str(tmp_path)})
    assert r.returncode == 0, r.stderr
    assert sorted(p.name for p in d.iterdir()) == ["50-bashclub-install.conf"]
    assert (d / "50-bashclub-install.conf").read_text().endswith("PasswordAuthentication no\n")


def test_plymouth_brings_what_its_initramfs_hook_needs():
    from bashclub_install.install import EXTRA
    # Gefunden im VM-Test 2026-10-24: update-initramfs scheiterte ohne fonts.conf
    # und ohne fc-cache (Paket fontconfig); im chroot nachgestellt und behoben
    assert {"plymouth", "fontconfig", "fonts-dejavu-core", "zstd"} <= set(EXTRA)


def test_issue_branding():
    from bashclub_install import product
    from bashclub_install.system import issue
    text = issue()
    # agetty setzt die Debian-Version aus /etc/os-release ein
    assert f"{product.NAME} (\\S{{VERSION_CODENAME}})" in text and "\\4" in text and "\\n" in text
    assert "Havora Workspace (" in issue("Havora Workspace")


@pytest.mark.parametrize("env,expected", [
    ({"BASHCLUB_THEME": "light"}, "38;5;166"), ({"BASHCLUB_THEME": "dark"}, "38;5;208"),
    ({"COLORFGBG": "0;15"}, "38;5;166"), ({"COLORFGBG": "15;0"}, "38;5;208"),
    ({"TERM": "linux"}, "38;5;208"), ({}, "38;5;208"),                  # ohne Terminal: dunkel
    ({"BASHCLUB_THEME": "light", "COLORTERM": "truecolor"}, "38;2;179;84;0"),
])
def test_shell_colors_follow_background(env, expected):
    import shutil
    import subprocess
    from pathlib import Path
    if not shutil.which("bash"):
        pytest.skip("bash fehlt")
    rc = Path(__file__).resolve().parent.parent / "shell" / "bashrc"
    base = {"PATH": "/usr/bin:/bin", "HOME": "/tmp", "TERM": "xterm-256color"}
    # -i: interaktiv; stdin ist keine Konsole, also keine OSC-11-Abfrage
    out = subprocess.run(["bash", "--norc", "-i", "-c", f". {rc}; echo \"$PS1\"; alias ls; echo \"$NEWT_COLORS\""],
                         capture_output=True, text=True, env={**base, **env}, stdin=subprocess.DEVNULL).stdout
    assert expected in out and "--color=auto" in out
    assert "actbutton=black,brown" in out                          # nmtui & Co. in bashclub-Farben


def test_memtest_through_signed_grub():
    from bashclub_install.install import EXTRA, PACKAGES
    # shim → signiertes GRUB → linux memtest; das legt bashclub-zbm-update ab
    # (shim direkt auf memtest scheiterte unter Secure Boot, gesehen 2026-10-24)
    assert "grub-efi-amd64-signed" in EXTRA and "bashclub-zfsbootmenu" in PACKAGES


def test_bashclub_keyring_from_server_or_iso():
    import base64
    from bashclub_install import install
    iso = install.KEYRING_SOURCE.read_bytes()
    armored = "\n".join(["-----BEGIN PGP PUBLIC KEY BLOCK-----", "Comment: Test", "",
                         *[base64.b64encode(iso).decode()[i:i + 64] for i in range(0, len(base64.b64encode(iso)), 64)],
                         "=abcd", "-----END PGP PUBLIC KEY BLOCK-----", ""])
    assert install.bashclub_keyring(lambda: armored) == (iso, install.KEYRING_URL)
    def offline():
        raise OSError("kein Netz")
    assert install.bashclub_keyring(offline) == (iso, str(install.KEYRING_SOURCE))
    assert install.bashclub_keyring(lambda: "<html>Fehlerseite</html>")[1] == str(install.KEYRING_SOURCE)


def test_sync_clock_waits_for_ntp_and_sets_rtc():
    import subprocess
    from bashclub_install import clock
    answers = iter(["no\n", "no\n", "yes\n"])
    calls, notes = [], []
    def run(argv, **kw):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, next(answers) if "show" in argv else "", "")
    assert clock.sync(notes.append, run, sleep=lambda s: None)
    assert calls[0] == ["timedatectl", "set-ntp", "true"] and calls[-1] == ["hwclock", "--systohc", "--utc"]
    assert not notes
    never = lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "no\n", "")
    assert not clock.sync(notes.append, never, sleep=lambda s: None, seconds=3)
    assert "nicht per NTP" in notes[0]


def test_mok_enroll_command_and_motd_hint():
    from bashclub_install.system import MOK_TARGET, motd
    files = motd()
    hint = files["40-bashclub-mok"]
    assert "/sys/firmware/efi" in hint and "is not enrolled" in hint and "bashclub-mok-enroll" in hint
    command = files["bashclub-mok-enroll"]
    assert f"cert={MOK_TARGET}" in command and "mokutil --import" in command


def test_wifi_packages_only_with_wifi_hardware(config, disks, tmp_path):
    from bashclub_install.install import EXTRA, WIFI_PACKAGES, wifi_packages
    cfg, _ = check(config, disks)
    net = tmp_path / "net"
    (net / "enp1s0").mkdir(parents=True)
    assert wifi_packages(cfg, net) == [] and "wpasupplicant" not in EXTRA
    (net / "wlp2s0" / "wireless").mkdir(parents=True)                    # WLAN-Karte, per Kabel installiert
    assert wifi_packages(cfg, net) == WIFI_PACKAGES and "wpasupplicant" in WIFI_PACKAGES
    cfg["network"]["wifi"] = {"ssid": "Heim"}
    assert wifi_packages(cfg, tmp_path / "fehlt") == WIFI_PACKAGES


def test_wifi_setup_detects_hardware(tmp_path):
    import subprocess
    from bashclub_install.system import motd
    files = motd()
    script = tmp_path / "wifi-setup"
    script.write_text(files["bashclub-wifi-setup"])
    root = tmp_path / "root"
    (root / "sys/class/net/enp1s0").mkdir(parents=True)
    detect = lambda: subprocess.run(["sh", str(script), "--detect"], env={"PATH": "/usr/bin:/bin", "BASHCLUB_ROOT": str(root)},
                                    capture_output=True, text=True).returncode
    assert detect() == 1
    (root / "sys/class/net/wlp2s0/wireless").mkdir(parents=True)
    assert detect() == 0
    hint = files["45-bashclub-wifi"]
    assert "dpkg -s wpasupplicant" in hint and "--detect" in hint and "bashclub-wifi-setup" in hint
    # Treiber → Firmware: Realtek-WLAN ja, Realtek-Ethernet (r8169) nein
    fw = lambda m: subprocess.run(["sh", "-c", files["bashclub-wifi-setup"].split("# Module der")[0] + f'firmware "{m}"'],
                                  capture_output=True, text=True).stdout.strip()
    assert fw("iwlwifi") == "firmware-iwlwifi" and fw("rtw88_8822ce") == "firmware-realtek"
    assert fw("r8169") == "" and fw("mt7921e") == "firmware-mediatek"


def test_package_roots_with_language_dispatch(tmp_path):
    """bashclub-base: je Sprache eine Fassung, Weichen wählen zur Laufzeit;
    Branding und Keyring als eigene Pakete (ADR 0010)."""
    import subprocess
    from bashclub_install import system
    mok = tmp_path / "mok.der"
    mok.write_bytes(b"\x30\x82")
    out = system.roots(tmp_path / "out", mok)
    base = out / "bashclub-base"
    assert {"de", "en", "fr"} <= {p.name for p in (base / "usr/lib/bashclub/l10n").iterdir()}
    for name in system.MOTD:
        assert (base / "etc/update-motd.d" / name).stat().st_mode & 0o111
    for command in system.COMMANDS:
        assert (base / command.lstrip("/")).stat().st_mode & 0o111
    assert (base / "usr/share/bashclub/mok.der").read_bytes() == b"\x30\x82"
    assert (out / "bashclub-branding-default/etc/issue").is_file()
    # Ruhiger Start: Migration und Cursor für Anmeldung und Notfall-Shell
    assert (base / system.QUIET_BOOT.lstrip("/")).stat().st_mode & 0o111
    for unit in ("getty@.service", "emergency.service", "rescue.service"):
        assert "setterm --term linux --cursor on" in (base / "usr/lib/systemd/system" / f"{unit}.d/bashclub-cursor.conf").read_text()
    assert (out / "bashclub-branding-default/usr/share/plymouth/themes/bashclub/bashclub.plymouth").is_file()
    assert (out / "bashclub-archive-keyring/usr/share/keyrings/bashclub-archive-keyring.gpg").stat().st_size > 1000
    # Sprachwahl: LANG der Sitzung, sonst /etc/default/locale, unbekannt → en
    lang = lambda env: subprocess.run(["sh", "-c", (base / "usr/lib/bashclub/l10n.sh").read_text().replace(
        "/usr/lib/bashclub/l10n", str(base / "usr/lib/bashclub/l10n")) + "bashclub_lang"],
        capture_output=True, text=True, env={"PATH": "/usr/bin:/bin", **env}).stdout.strip()
    assert lang({"LANG": "de_DE.UTF-8"}) == "de" and lang({"LANG": "fr_FR.UTF-8"}) == "fr"
    assert lang({"LANG": "xx_XX.UTF-8"}) == "en"
    en = (base / "usr/lib/bashclub/l10n/en/bashclub-ssh-keyonly").read_text()
    assert "Please" in en or "sudo" in en


FAKE_ZFS = """#!/usr/bin/env python3
# zfs/zpool für den Test von quiet-boot: Eigenschaften in $ZFS_STATE (JSON)
import json, os, sys
state = os.environ["ZFS_STATE"]
props = json.load(open(state))
cmd, args = os.path.basename(sys.argv[0]), sys.argv[1:]
if cmd == "zpool":
    print("rpool\\trpool/ROOT/debian")
elif args[0] == "list":
    sys.exit(0 if args[-1] in props else 1)
elif args[0] == "set":
    key, value = args[1].split("=", 1)
    props[args[2]][key] = value
    json.dump(props, open(state, "w"))
elif args[0] == "get":
    out, prop, root = args[args.index("-o") + 1], args[-2], args[-1]
    names = [d for d in props if d == root or ("-r" in args and d.startswith(root + "/"))]
    for d in names:
        value = props[d].get(prop)
        if "-s" in args and value is None:
            continue
        print("\\t".join({"name": d, "value": value or "-"}[o] for o in out.split(",")))
"""


def test_quiet_boot_adds_missing_parameters_once(tmp_path):
    """Ruhiger Start auf bestehenden Systemen (postinst von bashclub-base):
    fehlende Parameter ergänzen, Gesetztes behalten, nur einmal."""
    import json
    import os
    import subprocess
    from bashclub_install import system
    for name in ("zfs", "zpool"):
        (tmp_path / name).write_text(FAKE_ZFS)
        (tmp_path / name).chmod(0o755)
    script = tmp_path / "quiet-boot"
    script.write_text(system.quiet_boot())
    state = tmp_path / "state.json"
    env = {"PATH": f"{tmp_path}:/usr/bin:/bin", "ZFS_STATE": str(state)}
    run = lambda *a: subprocess.run(["sh", str(script), *a], env=env, capture_output=True, text=True, check=True)
    props = lambda: json.load(open(state))
    cl = "org.zfsbootmenu:commandline"
    state.write_text(json.dumps({"rpool/ROOT": {cl: "quiet splash loglevel=7"},
                                 "rpool/ROOT/debian": {}, "rpool/ROOT/test": {cl: "nosplash init=/bin/false"}}))
    run()
    assert props()["rpool/ROOT"][cl] == ("quiet splash loglevel=7 vt.global_cursor_default=0")
    assert props()["rpool/ROOT/test"][cl] == ("nosplash init=/bin/false quiet loglevel=3 "
                                             "vt.global_cursor_default=0")
    assert cl not in props()["rpool/ROOT/debian"]
    assert props()["rpool/ROOT"]["org.bashclub:quiet-boot"] == str(system.QUIET_BOOT_VERSION)
    # Einmal: was der Admin danach entfernt, bleibt entfernt; --force ergänzt
    p = props()
    p["rpool/ROOT"][cl] = "splash"
    state.write_text(json.dumps(p))
    run()
    assert props()["rpool/ROOT"][cl] == "splash"
    run("--force")
    assert props()["rpool/ROOT"][cl] == "splash quiet loglevel=3 vt.global_cursor_default=0"
    # Ohne jeden Wert: der ruhige Start auf ROOT, wie der Installer ihn setzt
    state.write_text(json.dumps({"rpool/ROOT": {}, "rpool/ROOT/debian": {}}))
    run()
    assert props()["rpool/ROOT"][cl] == system.BOOT_CMDLINE
    # Ohne ZFS (z. B. Container) nichts tun
    assert subprocess.run(["sh", str(script)], env={"PATH": "/usr/bin:/bin"}).returncode == 0
    assert os.access(script, os.R_OK)


def test_product_name_from_one_file():
    """Der Name steht nur in product.env (docs/umbenennung.md): Code und
    Übersetzungen enthalten ihn nicht fest."""
    import subprocess
    from pathlib import Path
    from bashclub_install import product
    root = Path(__file__).resolve().parent.parent
    assert product.NAME and product.SLUG and " " not in product.SLUG
    hits = subprocess.run(["grep", "-rIl", "--include=*.py", "--include=*.po", "--include=*.cfg", "--include=*.in",
                           "--include=*.svg", "--include=*.service", product.NAME, "bashclub_install", "po", "iso"],
                          cwd=root, capture_output=True, text=True).stdout.split()
    assert [h for h in hits if not h.startswith("bashclub_install/locale/")] == []


def test_meta_package_installed(tmp_path):
    """Das Metapaket (Name aus product.env) kommt mit, damit spätere Bausteine
    als neue Abhängigkeit per apt upgrade nachkommen."""
    from bashclub_install import product
    from bashclub_install.install import PACKAGES, _package_files
    assert PACKAGES[-1] == product.BASE_SLUG
    for prefix in PACKAGES:
        name = prefix + "6.12.48+deb13-amd64" if prefix.endswith("-") else prefix
        (tmp_path / f"{name}_1.0+b1_all.deb").touch()
    # <slug> darf nicht <slug>-irgendwas treffen
    (tmp_path / f"{product.BASE_SLUG}-extra_1.0_all.deb").touch()
    chosen = [f.name for f in _package_files(tmp_path)]
    assert chosen[-1] == f"{product.BASE_SLUG}_1.0+b1_all.deb" and len(chosen) == len(PACKAGES)


def test_motd_and_issue_after_probe_fallback(tmp_path):
    import subprocess
    from bashclub_install.system import MOTD, PROBE_FAILED, motd
    script = motd()["30-bashclub-be"]
    assert "30-bashclub-be" in MOTD and PROBE_FAILED in script
    marker = tmp_path / "probe-failed"
    path = tmp_path / "30-bashclub-be"
    path.write_text(script.replace(PROBE_FAILED, str(marker)))
    run = lambda *a: subprocess.run(["sh", str(path), *a], capture_output=True, text=True).stdout
    assert run() == "" and run("--issue") == ""                           # kein Rückfall: nichts
    marker.write_text("2026-10-25 12:00: Probe von rpool/ROOT/debian nicht bestätigt\n")
    assert "bashclub-be ack" in run() and "vorige Stand" in run()
    issue = run("--issue")
    assert issue.startswith("\\e{red}") and "vorige Stand" in issue and "\033" not in issue


def test_debian_sources_https_by_default(config, disks):
    from bashclub_install.install import sources
    cfg, _ = check(config, disks)                                         # Vorgabe aus dem Schema
    text = sources(cfg)["debian.sources"]
    assert "URIs: https://deb.debian.org/debian\n" in text and "URIs: https://deb.debian.org/debian-security\n" in text
    cfg["mirror"] = "https://mirror.example.org/pub/linux/debian-archive"  # Mirror ohne /debian am Ende
    assert "URIs: https://security.debian.org/debian-security\n" in sources(cfg)["debian.sources"]


def test_updates_conf_from_answer_file(config, disks):
    from bashclub_install.install import PACKAGES, updates_conf
    cfg, _ = check(config, disks)                                         # Uhrzeiten aus dem Schema
    text = updates_conf(cfg)
    assert "AUTO=yes\n" in text and 'UPDATE_CALENDAR="hourly"\n' in text
    assert "REBOOT=window\n" in text and 'REBOOT_CALENDAR="*-*-* 04:30:00"\n' in text
    cfg["updates"] = {"auto": False, "reboot": "never", "time": "02:00", "reboot_time": "04:30"}
    assert "AUTO=no\n" in updates_conf(cfg) and "REBOOT=never\n" in updates_conf(cfg)
    assert 'UPDATE_CALENDAR="*-*-* 02:00:00"\n' in updates_conf(cfg)
    assert "bashclub-updates" in PACKAGES


def test_updates_time_format(config, disks):
    config["updates"] = {"auto": True, "reboot": "window", "reboot_time": "4:30"}
    cfg, findings = check(config, disks)
    assert cfg is None and findings[0].path == "updates/reboot_time"


def test_kernel_line_from_boot_menu(config, disks, tmp_path, monkeypatch):
    """Eintrag „neue Hardware“ (bashclub.kernel=current) → Linie aktuell, sonst
    stable; die Antwortdatei übersteuert (bashclub-os#42)."""
    cmdline = tmp_path / "cmdline"
    monkeypatch.setattr(config_mod, "CMDLINE", cmdline)
    cmdline.write_text("boot=live components bashclub.kernel=current quiet\n")
    assert config_mod.check(config, disks)[0]["kernel_line"] == "current"
    assert config_mod.check({**config, "kernel_line": "stable"}, disks)[0]["kernel_line"] == "stable"
    cmdline.write_text("boot=live components\n")
    assert config_mod.check(config, disks)[0]["kernel_line"] == "stable"
    cmdline.write_text("boot=live bashclub.kernel=quatsch\n")
    assert config_mod.boot_kernel_line() is None
    monkeypatch.setattr(config_mod, "CMDLINE", tmp_path / "fehlt")
    assert config_mod.check(config, disks)[0]["kernel_line"] == "stable"
    cfg, findings = config_mod.check({**config, "kernel_line": "aktuell"}, disks)
    assert any("kernel_line" in str(f) for f in findings)


def test_sources_kernel_line_current(config, disks):
    from bashclub_install import install
    cfg, _ = config_mod.check({**config, "kernel_line": "current"}, disks)
    assert "Suites: trixie trixie-updates trixie-backports\n" in install.sources(cfg)["debian.sources"]
    assert "Suites: trixie-security\n" in install.sources(cfg)["debian.sources"]
    cfg["kernel_line"] = "stable"
    assert "backports" not in install.sources(cfg)["debian.sources"]
    pin = install.backports_pin("trixie")
    assert "Package: linux-* firmware-*\nPin: release n=trixie-backports\nPin-Priority: 500\n" in pin


def test_package_files_per_kernel_line(tmp_path, monkeypatch):
    """Beide Linien auf der ISO: Metapaket der Linie und die Module, von denen
    es abhängt; ohne -backports gibt es nur stable."""
    from bashclub_install import install
    from bashclub_install.install import PACKAGES, _package_files, kernel_lines
    for prefix in PACKAGES[1:]:
        if not prefix.endswith("-"):
            (tmp_path / f"{prefix}_1.0+b1_all.deb").touch()
    (tmp_path / "bashclub-zfs-kernel_6.12.121-1+b1_amd64.deb").touch()
    for abi in ("6.12.121+deb13-amd64", "7.3.4+deb13-amd64"):
        (tmp_path / f"openzfs-zfs-modules-{abi}_2.4.5-1+b1_amd64.deb").touch()
    assert kernel_lines(tmp_path) == ("stable",)
    with pytest.raises(install.InstallError, match="bashclub-zfs-kernel-backports"):
        _package_files(tmp_path, "current")
    (tmp_path / "bashclub-zfs-kernel-backports_7.3.4-1~bpo13+1+b1_amd64.deb").touch()
    assert kernel_lines(tmp_path) == ("stable", "current")
    depends = {"bashclub-zfs-kernel": {"linux-image-6.12.121+deb13-amd64", "openzfs-zfs-modules-6.12.121+deb13-amd64"},
               "bashclub-zfs-kernel-backports": {"linux-image-7.3.4+deb13-amd64",
                                                 "openzfs-zfs-modules-7.3.4+deb13-amd64"}}
    monkeypatch.setattr(install, "_depends", lambda deb: depends[deb.name.split("_")[0]])
    stable = [f.name for f in _package_files(tmp_path, "stable")]
    current = [f.name for f in _package_files(tmp_path, "current")]
    assert stable[:2] == ["bashclub-zfs-kernel_6.12.121-1+b1_amd64.deb",
                          "openzfs-zfs-modules-6.12.121+deb13-amd64_2.4.5-1+b1_amd64.deb"]
    assert current[:2] == ["bashclub-zfs-kernel-backports_7.3.4-1~bpo13+1+b1_amd64.deb",
                           "openzfs-zfs-modules-7.3.4+deb13-amd64_2.4.5-1+b1_amd64.deb"]
    assert stable[2:] == current[2:] and len(current) == len(PACKAGES)
