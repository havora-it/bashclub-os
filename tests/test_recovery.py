"""Wiederherstellung (bashclub-recovery) mit Attrappen für Befehle und Dialoge."""

import hashlib
from pathlib import Path

import pytest

from bashclub_install import recovery, wizard
from test_wizard import ScriptedUI

ROOT = Path(__file__).resolve().parent.parent
# Testschlüssel, abgeleitet statt als Zeichenkette (gitleaks)
KEY = hashlib.sha256(b"bashclub-recovery-test").hexdigest()

ZPOOL_IMPORT = """   pool: rpool
     id: 1234567890
  state: ONLINE
 status: The pool was last accessed by another system.
 action: The pool can be imported using its name or numeric identifier and
\tthe '-f' flag.
 config:

\trpool                                          ONLINE
\t  mirror-0                                     ONLINE
\t    scsi-0QEMU_QEMU_HARDDISK_drive-scsi1-part2 ONLINE
\t    scsi-0QEMU_QEMU_HARDDISK_drive-scsi2-part2 ONLINE

   pool: tank
     id: 99
  state: DEGRADED
 config:
"""


class FakeSystem:
    """Antworten je Befehl (Tupel oder Präfix-Tupel); merkt sich die Aufrufe."""

    def __init__(self, answers=None):
        self.answers = answers or {}
        self.calls, self.inputs = [], []

    def _answer(self, argv, input):
        for length in range(len(argv), 0, -1):
            found = self.answers.get(tuple(argv[:length]))
            if callable(found):
                found = found(input)
            if found is not None:
                return found if isinstance(found, tuple) else (0, found, "")
        return 0, "", ""

    def call(self, argv, input=None):
        self.calls.append(list(argv))
        self.inputs.append(input)
        return self._answer(argv, input)

    def capture(self, argv, input=None, check=True):
        code, out, err = self.call(argv, input)
        if check and code != 0:
            raise recovery.RecoveryError(err or str(code))
        return out

    def ok(self, argv):
        return self.call(argv)[0] == 0

    def interactive(self, argv, env=None):
        self.calls.append(["<interaktiv>", *argv])
        return 0

    def ran(self, *argv):
        return list(argv) in self.calls


def check(number, line):
    return hashlib.sha256(f"havora-recovery:{number}:{line}".encode()).hexdigest()[:2]


def printed(key=KEY):
    """Der Ausdruck: 4 Zeilen „gggg gggg gggg gggg  pp“."""
    rows = []
    for n in range(4):
        line = key[n * 16:(n + 1) * 16]
        rows.append(" ".join(line[i:i + 4] for i in range(0, 16, 4)) + "  " + check(n + 1, line))
    return rows


@pytest.fixture(autouse=True)
def state(tmp_path, monkeypatch):
    monkeypatch.setattr(recovery, "STATE", tmp_path / "run")
    monkeypatch.setattr(recovery, "AUTHORIZED_KEYS", tmp_path / "root/.ssh/authorized_keys")
    monkeypatch.setattr(recovery, "SUDOERS", tmp_path / "sudoers.d/bashclub-recovery")
    monkeypatch.setattr(recovery, "SSHD_DROPIN", tmp_path / "sshd_config.d/10-bashclub-recovery.conf")
    (tmp_path / "sudoers.d").mkdir()
    return tmp_path


# --- Pools ---------------------------------------------------------------------

def test_importable_reads_name_state_status():
    pools = recovery.importable(FakeSystem({("zpool", "import"): ZPOOL_IMPORT}))
    assert [p["name"] for p in pools] == ["rpool", "tank"]
    assert pools[0]["state"] == "ONLINE" and "another system" in pools[0]["status"]
    assert pools[1] == {"name": "tank", "id": "99", "state": "DEGRADED", "status": ""}


def test_import_adopts_hostid_of_pool_instead_of_force():
    system = FakeSystem({
        ("lsblk", "-Pnpo", "NAME,FSTYPE"): 'NAME="/dev/sda1" FSTYPE="vfat"\nNAME="/dev/sda2" FSTYPE="zfs_member"\n',
        ("blkid",): "/dev/sdc1\n/dev/sda2\n",
        ("zdb", "-l", "/dev/sdc1"): "    name: 'tank'\n    hostid: 1\n",
        ("zdb", "-l", "/dev/sda2"): "    name: 'rpool'\n    hostid: 2882400001\n    hostname: 'server'\n"})
    recovery.import_pool(system, "rpool", readonly=True)
    assert system.ran("zgenhostid", "-f", "abcdef01")
    assert system.calls[-1] == ["zpool", "import", "-N", "-R", "/mnt", "-o", "readonly=on", "rpool"]


def test_import_without_hostid_and_error_needs_force():
    message = "cannot import 'rpool': pool was previously in use from another system.\nuse 'zpool import -f'"
    system = FakeSystem({("zpool", "import", "-N"): (1, "", message)})
    with pytest.raises(recovery.RecoveryError) as e:
        recovery.import_pool(system, "rpool")
    assert recovery.needs_force(str(e.value))
    assert not any(c[0] == "zgenhostid" for c in system.calls)
    assert not recovery.needs_force("cannot import 'rpool': no such pool available")


def test_mount_system_mounts_bootfs_then_rest():
    system = FakeSystem({("zpool", "get", "-H", "-o", "value", "bootfs", "rpool"): "rpool/ROOT/debian\n",
                         ("findmnt",): (1, "", "")})
    assert recovery.mount_system(system, "rpool") == "rpool/ROOT/debian"
    assert system.ran("zfs", "mount", "rpool/ROOT/debian") and system.ran("zfs", "mount", "-a")


def test_mount_system_refuses_other_be_already_mounted():
    system = FakeSystem({("findmnt",): "rpool/ROOT/alt zfs\n"})
    with pytest.raises(recovery.RecoveryError):
        recovery.mount_system(system, "rpool", "rpool/ROOT/debian")


# --- Schlüssel --------------------------------------------------------------------

def test_locked_lists_encryption_roots_without_key():
    system = FakeSystem({("zfs", "list", "-H", "-o", "name,encryptionroot,keystatus,keyformat"):
                         "rpool\t-\t-\tnone\nrpool/hv\trpool/hv\tunavailable\tpassphrase\n"
                         "rpool/hv/data\trpool/hv\tunavailable\tpassphrase\nrpool/x\trpool/x\tavailable\thex\n"})
    assert recovery.locked(system) == [("rpool/hv", "passphrase")]


def test_recovery_key_lines_with_check_digits():
    rows = printed()
    assert recovery.parse_key_line(1, rows[0]) == KEY[:16]
    assert recovery.parse_key("\n".join(rows)) == KEY
    assert recovery.parse_key(KEY.upper()) == KEY                      # ohne Prüfzeichen, groß
    with pytest.raises(recovery.RecoveryError, match="Zeile 2"):
        recovery.parse_key_line(2, rows[0])                            # vertauschte Zeile
    with pytest.raises(recovery.RecoveryError, match="Prüfzeichen"):
        recovery.parse_key_line(1, rows[0][:-1] + ("0" if rows[0][-1] != "0" else "1"))
    with pytest.raises(recovery.RecoveryError, match="nur 0–9"):
        recovery.parse_key_line(1, rows[0].replace("3", "o", 1))
    with pytest.raises(recovery.RecoveryError, match="Zeichen"):
        recovery.parse_key(KEY[:60])


def test_unlock_passes_key_on_stdin_only():
    system = FakeSystem({("findmnt",): "rpool/ROOT/debian zfs\n"})
    recovery.unlock(system, "rpool/hv", KEY)
    assert system.calls[0] == ["zfs", "load-key", "-L", "prompt", "rpool/hv"]
    assert system.inputs[0] == KEY + "\n"
    assert all(KEY not in " ".join(c) for c in system.calls)
    assert system.ran("zfs", "mount", "-a")


def test_unlock_wrong_key_reports_zfs_message():
    system = FakeSystem({("zfs", "load-key"): (255, "", "Key load error: Incorrect key provided for 'rpool/hv'.")})
    with pytest.raises(recovery.RecoveryError, match="Incorrect key"):
        recovery.unlock(system, "rpool/hv", "falsch")


def test_clevis_key_reads_jwe(tmp_path):
    jwe = tmp_path / "key.jwe"
    jwe.write_text("eyJhbGciOi.jwe")
    system = FakeSystem({("clevis", "decrypt"): KEY + "\n"})
    assert recovery.clevis_key(system, jwe) == KEY
    assert system.inputs[0] == "eyJhbGciOi.jwe"


# --- Boot Environments ----------------------------------------------------------------

def test_clone_creates_new_be_and_sets_bootfs():
    system = FakeSystem({("zfs", "list", "-H", "-o", "name", "rpool/ROOT/recovery-1"): (1, "", "no such dataset"),
                         ("zfs", "list", "-H", "-o", "name", "-r", "-t", "filesystem", "rpool/ROOT/debian"):
                         "rpool/ROOT/debian\n"})
    assert recovery.clone(system, "rpool/ROOT/debian@vorher", "recovery-1") == "rpool/ROOT/recovery-1"
    assert system.ran("zfs", "clone", "-o", "canmount=noauto", "-o", "mountpoint=/", "rpool/ROOT/debian@vorher",
                      "rpool/ROOT/recovery-1")
    assert system.ran("zpool", "set", "bootfs=rpool/ROOT/recovery-1", "rpool")
    assert not any(c[:2] == ["zfs", "rollback"] or c[:2] == ["zfs", "destroy"] for c in system.calls)


def test_clone_refuses_existing_name():
    with pytest.raises(recovery.RecoveryError):
        recovery.clone(FakeSystem(), "rpool/ROOT/debian@vorher", "debian")


def test_snapshots_and_environments():
    system = FakeSystem({
        ("zfs", "list", "-H", "-o", "name", "-d", "1", "-t", "filesystem", "rpool/ROOT"):
            "rpool/ROOT\nrpool/ROOT/debian\nrpool/ROOT/fallback-1\n",
        ("zfs", "list", "-H", "-t", "snapshot"): "rpool/ROOT/debian@werkseinstellung\tMon Nov 10 10:00 2026\tfactory\n"
                                                 "rpool/ROOT/debian@vorher\tTue Nov 11 10:00 2026\t-\n"})
    assert recovery.boot_environments(system, "rpool") == ["rpool/ROOT/debian", "rpool/ROOT/fallback-1"]
    assert recovery.snapshots(system, "rpool/ROOT/debian")[1] == ("rpool/ROOT/debian@vorher", "Tue Nov 11 10:00 2026", "")


ZPOOL_VERBOSE = ("rpool\t9.50G\t2G\t-\t-\t1%\t21%\t1.00x\tONLINE\t-\n"
                 "\tmirror-0\t9.50G\t2G\t-\t-\t1%\t21%\t-\tONLINE\n"
                 "\t/dev/sda2\t-\t-\t-\t-\t-\t-\t-\tONLINE\n"
                 "\t/dev/sdb2\t-\t-\t-\t-\t-\t-\t-\tONLINE\n")


def esp_system(more=None):
    answers = {("zpool", "list", "-vHPL", "rpool"): ZPOOL_VERBOSE,
               ("lsblk", "-dno", "PKNAME", "/dev/sda2"): "sda\n", ("lsblk", "-dno", "PKNAME", "/dev/sdb2"): "sdb\n",
               ("lsblk", "-Pnpo", "NAME,PARTTYPE", "/dev/sda"):
                   f'NAME="/dev/sda" PARTTYPE=""\nNAME="/dev/sda1" PARTTYPE="{recovery.ESP_TYPE.upper()}"\n'
                   'NAME="/dev/sda2" PARTTYPE="6a898cc3-1dd2-11b2-99a6-080020736631"\n',
               ("lsblk", "-Pnpo", "NAME,PARTTYPE", "/dev/sdb"):
                   f'NAME="/dev/sdb" PARTTYPE=""\nNAME="/dev/sdb1" PARTTYPE="{recovery.ESP_TYPE}"\n',
               ("lsblk", "-dno", "PKNAME", "/dev/sda1"): "sda\n", ("lsblk", "-dno", "PKNAME", "/dev/sdb1"): "sdb\n",
               ("lsblk", "-dno", "PARTN"): "1\n"}
    answers.update(more or {})
    return FakeSystem(answers)


def test_esps_on_disks_of_pool():
    assert recovery.esps(esp_system(), "rpool") == ["/dev/sda1", "/dev/sdb1"]


def test_activate_clears_probe_state_on_esps(state):
    system = esp_system()
    recovery.activate(system, "rpool/ROOT/fallback-1")
    assert system.ran("zpool", "set", "bootfs=rpool/ROOT/fallback-1", "rpool")
    assert system.ran("mount", "-t", "vfat", "/dev/sda1", str(state / "run/esp"))


def test_rewrite_boot_like_installer(state, monkeypatch):
    monkeypatch.setattr(recovery, "bind", lambda *a, **k: None)
    monkeypatch.setattr(recovery, "unbind", lambda *a, **k: None)
    system = esp_system({("findmnt",): "rpool/ROOT/debian zfs\n"})
    assert recovery.rewrite_boot(system, "rpool", bios=True, efi=True, out=lambda _t: None) == ["/dev/sda1", "/dev/sdb1"]
    assert system.ran("chroot", "/mnt", "bashclub-zbm-update", "--install", "--bios", "/dev/sda1", "/dev/sdb1")
    assert system.ran("chroot", "/mnt", "syslinux", "--install", "--directory", "/syslinux", "/dev/sdb1")
    assert system.ran("sgdisk", "-A", "1:set:2", "/dev/sda")
    assert system.ran("dd", "bs=440", "count=1", "conv=notrunc", "if=/mnt/usr/lib/syslinux/mbr/gptmbr.bin", "of=/dev/sdb")
    assert not any(c[0] == "mkfs.vfat" for c in system.calls)


def test_rewrite_boot_without_efi_and_with_format(monkeypatch):
    monkeypatch.setattr(recovery, "bind", lambda *a, **k: None)
    monkeypatch.setattr(recovery, "unbind", lambda *a, **k: None)
    system = esp_system({("findmnt",): "rpool/ROOT/debian zfs\n"})
    recovery.rewrite_boot(system, "rpool", bios=False, efi=False, reformat=True, out=lambda _t: None)
    assert system.ran("mkfs.vfat", "-F", "32", "-n", "ESP", "/dev/sda1")
    assert system.ran("chroot", "/mnt", "bashclub-zbm-update", "--install", "--no-efi-entries", "/dev/sda1", "/dev/sdb1")
    assert not any("syslinux" in c for c in system.calls)


def test_rewrite_boot_needs_mounted_system():
    with pytest.raises(recovery.RecoveryError):
        recovery.rewrite_boot(esp_system({("findmnt",): (1, "", "")}), "rpool", efi=False)


def test_boot_entry_is_first_disk_of_brand():
    system = FakeSystem({("efibootmgr",): "BootCurrent: 0002\nBootOrder: 0002,0000,0001,0003\n"
                                         "Boot0000* bashclub 1 (vorige Version)\tHD(1,GPT,…)\n"
                                         "Boot0001* bashclub memtest\tHD(1,GPT,…)\n"
                                         "Boot0002* UEFI QEMU DVD-ROM QM00003 \tPciRoot(0x0)\n"
                                         "Boot0003* bashclub 1\tHD(1,GPT,…)/File(\\EFI\\bashclub\\shimx64.efi)\n"
                                         "Boot0004* bashclub 2\tHD(1,GPT,…)\n"})
    assert recovery.boot_entry(system) == "0003"


# --- SSH ------------------------------------------------------------------------------

def test_one_time_password_readable():
    word = recovery.one_time_password()
    assert len(word) == 19 and word.count("-") == 3
    assert set(word.replace("-", "")) <= set(recovery.PASSWORD_ALPHABET)
    assert recovery.one_time_password() != word


def test_sshd_config_root_only_with_key():
    text = recovery.sshd_config(False, "root")
    assert "AllowUsers root\n" in text and "PasswordAuthentication no" in text
    assert "PermitRootLogin prohibit-password" in text
    assert "PasswordAuthentication yes" in recovery.sshd_config(True, "root recovery")


def test_ssh_on_with_key_and_off(state):
    system = FakeSystem({("id", "recovery"): (1, "", "no such user"), ("sh", "-c"): "256 SHA256:abc root@live (ED25519)\n"})
    secret, prints = recovery.ssh_on(system, ["ssh-ed25519 AAAAtest admin"])
    assert secret is None and prints == ["256 SHA256:abc root@live (ED25519)"]
    assert (state / "root/.ssh/authorized_keys").read_text() == "ssh-ed25519 AAAAtest admin\n"
    assert "PasswordAuthentication no" in (state / "sshd_config.d/10-bashclub-recovery.conf").read_text()
    assert system.ran("ssh-keygen", "-A") and system.ran("systemctl", "restart", "ssh.service")
    recovery.ssh_on(system, ["ssh-ed25519 AAAAtest admin"])
    assert system.calls.count(["ssh-keygen", "-A"]) == 1                 # Host-Schlüssel einmal je Start
    assert (state / "root/.ssh/authorized_keys").read_text().count("AAAAtest") == 1
    recovery.ssh_off(system)
    assert not (state / "root/.ssh/authorized_keys").exists()
    assert system.ran("systemctl", "mask", "ssh.service")


def test_ssh_on_with_one_time_password(state):
    system = FakeSystem({("id", "recovery"): (1, "", "no such user")})
    secret, _prints = recovery.ssh_on(system, password=True)
    assert system.ran("useradd", "-m", "-s", "/bin/bash", "recovery")
    assert system.inputs[system.calls.index(["chpasswd"])] == f"recovery:{secret}\n"
    assert (state / "sudoers.d/bashclub-recovery").read_text() == "recovery ALL=(ALL) NOPASSWD:ALL\n"
    config = (state / "sshd_config.d/10-bashclub-recovery.conf").read_text()
    assert "AllowUsers root recovery" in config and "PasswordAuthentication yes" in config


def test_fetch_keys_keeps_valid_only():
    system = FakeSystem({("curl",): "ssh-ed25519 AAAAgut a\n# Kommentar\nkaputt\n",
                         ("ssh-keygen", "-l", "-f", "/dev/stdin"):
                             lambda data: (0, "256 SHA256:x", "") if data.startswith("ssh-") else (255, "", "invalid")})
    assert recovery.fetch_keys(system, "https://example.org/a.keys") == ["ssh-ed25519 AAAAgut a"]
    with pytest.raises(recovery.RecoveryError):
        recovery.fetch_keys(FakeSystem({("curl",): (22, "", "404")}), "https://example.org/x")


# --- Erweiterungen, Diagnose -----------------------------------------------------------

def test_extensions_with_translated_labels(tmp_path):
    d = tmp_path / "recovery.d"
    d.mkdir()
    (d / "50-havora").write_text("#!/bin/sh\n# label: Daten mit havora entsperren\n# label[en]: Unlock with havora\n")
    (d / "50-havora").chmod(0o755)
    (d / "60-aus").write_text("#!/bin/sh\n# label: nicht ausführbar\n")
    assert recovery.extensions(d, "de") == [(d / "50-havora", "Daten mit havora entsperren")]
    assert recovery.extensions(d, "en")[0][1] == "Unlock with havora"
    assert recovery.extensions(tmp_path / "fehlt") == []


def test_removable_targets_skip_esp_and_mounted():
    system = FakeSystem({("lsblk", "-Pnpo"):
                         f'NAME="/dev/sda1" TYPE="part" FSTYPE="vfat" SIZE="2G" LABEL="ESP" PARTTYPE="{recovery.ESP_TYPE}" MOUNTPOINTS=""\n'
                         'NAME="/dev/sdc1" TYPE="part" FSTYPE="vfat" SIZE="16G" LABEL="STICK" PARTTYPE="0x c" MOUNTPOINTS=""\n'
                         'NAME="/dev/sdd1" TYPE="part" FSTYPE="iso9660" SIZE="1G" LABEL="ISO" PARTTYPE="" MOUNTPOINTS="/run/live/medium"\n'})
    assert [d for d, _label in recovery.removable_targets(system)] == ["/dev/sdc1"]


def test_collect_writes_archive(state):
    system = FakeSystem({("findmnt",): (1, "", "")})
    archive = recovery.collect(system, state / "out")
    assert archive.parent == state / "out" and archive.name.startswith("diagnose-")
    assert any(c[:2] == ["tar", "-czf"] for c in system.calls)
    assert any(c == ["zpool", "status", "-v"] for c in system.calls)


# --- Menü ---------------------------------------------------------------------------------

def menu_system(more=None):
    answers = {("zpool", "list", "-H", "-o", "name,health"): "rpool\tONLINE\n",
               ("zpool", "get", "-H", "-o", "value", "readonly", "rpool"): "off\n",
               ("zpool", "get", "-H", "-o", "value", "bootfs", "rpool"): "rpool/ROOT/debian\n",
               ("zfs", "list", "-H", "-o", "name", "-d", "1", "-t", "filesystem", "rpool/ROOT"):
                   "rpool/ROOT\nrpool/ROOT/debian\n",
               ("zfs", "list", "-H", "-t", "snapshot"): "rpool/ROOT/debian@vorher\tTue Nov 11 10:00 2026\tmanual\n",
               ("systemctl", "is-active"): (3, "", "")}
    answers.update(more or {})
    return FakeSystem(answers)


def test_menu_rollback_needs_typed_snapshot_name():
    system = menu_system()
    ui = ScriptedUI(["rollback", "rpool/ROOT/debian@vorher", "falsch"])
    recovery.Menu(ui, system).do_be()
    assert not any(c[:2] == ["zfs", "rollback"] for c in system.calls)
    assert "Nicht bestätigt" in ui.messages[-1]
    ui = ScriptedUI(["rollback", "rpool/ROOT/debian@vorher", "vorher"])
    recovery.Menu(ui, system).do_be()
    assert system.ran("zfs", "rollback", "-r", "rpool/ROOT/debian@vorher")


def test_menu_clone_is_default_way_back():
    system = menu_system({("zfs", "list", "-H", "-o", "name", "-r", "-t", "filesystem", "rpool/ROOT/debian"):
                            "rpool/ROOT/debian\n"})
    system.answers[("zfs", "list", "-H", "-o", "name")] = (1, "", "")
    ui = ScriptedUI(["clone", "rpool/ROOT/debian@vorher", True])
    recovery.Menu(ui, system).do_be()
    assert any(c[:2] == ["zfs", "clone"] for c in system.calls)
    assert "Neues Boot Environment" in ui.messages[-1]


def test_menu_readonly_pool_offers_no_changes():
    system = menu_system({("zpool", "get", "-H", "-o", "value", "readonly", "rpool"): "on\n"})
    ui = ScriptedUI([None])
    recovery.Menu(ui, system).do_be()
    assert ui.choices[0] == ["show"]


def test_menu_unlock_with_printed_key_line_by_line():
    rows = printed()
    system = menu_system({("zfs", "list", "-H", "-o", "name,encryptionroot,keystatus,keyformat"):
                            "rpool/hv\trpool/hv\tunavailable\tpassphrase\n", ("findmnt",): (1, "", "")})
    wrong = rows[1].replace(rows[1][0], "0" if rows[1][0] != "0" else "1", 1)
    ui = ScriptedUI(["recovery", rows[0], wrong, rows[1], rows[2], rows[3]])
    recovery.Menu(ui, system).do_unlock()
    assert "Zeile 2" in ui.messages[0]                     # Tippfehler sofort gemeldet
    assert system.inputs[system.calls.index(["zfs", "load-key", "-L", "prompt", "rpool/hv"])] == KEY + "\n"
    assert "entsperrt" in ui.messages[-1]


def test_menu_import_asks_before_force():
    message = "cannot import 'rpool': pool was previously in use from another system."
    system = FakeSystem({("zpool", "list", "-H", "-o", "name,health"): "", ("zpool", "import"): ZPOOL_IMPORT,
                         ("zpool", "import", "-N"): (1, "", message)})
    ui = ScriptedUI(["rpool", "ro", False])
    recovery.Menu(ui, system).do_import()
    assert not any("-f" in c for c in system.calls)
    assert system.ran("zpool", "import", "-N", "-R", "/mnt", "-o", "readonly=on", "rpool")


def test_main_menu_lists_actions_and_leaves_with_reboot(monkeypatch):
    monkeypatch.setattr(wizard, "apply_keyboard", lambda layout: None)
    system = menu_system({("efibootmgr",): "Boot0003* bashclub 1\tHD()\n", ("locale", "-a"): "C.utf8\nde_DE.utf8\n"})
    ui = ScriptedUI(["de", "de", "reboot", True])
    assert recovery.Menu(ui, system).run() == recovery.REBOOT
    keys = ui.choices[2]
    for key in ("overview", "import", "be", "chroot", "boot", "scrub", "diagnose", "network", "ssh", "shell", "reboot"):
        assert key in keys
    assert system.ran("zpool", "export", "rpool")
    assert system.ran("efibootmgr", "-q", "-n", "0003")
    assert system.calls[-1] == ["sh", "-c", "sync; sleep 1; echo b >/proc/sysrq-trigger"]


def test_cli_rollback_needs_yes(capsys):
    system = menu_system()
    assert recovery.main(["be", "rollback", "rpool/ROOT/debian@vorher"], system=system) == recovery.FAILED
    assert "--yes" in capsys.readouterr().err
    assert recovery.main(["boot", "--format"], system=system) == recovery.FAILED


def test_cli_unlock_recovery_key_from_stdin(monkeypatch):
    import io
    monkeypatch.setattr("sys.stdin", io.StringIO(" ".join(printed()) + "\n"))
    system = FakeSystem({("findmnt",): (1, "", "")})
    assert recovery.main(["unlock", "--recovery-key", "rpool/hv"], system=system) == recovery.OK
    assert system.inputs[0] == KEY + "\n"


# --- ISO --------------------------------------------------------------------------------------

def test_boot_menus_have_recovery_entry():
    grub = (ROOT / "iso/bootloaders/grub.cfg").read_text()
    isolinux = (ROOT / "iso/bootloaders/live.cfg.in").read_text()
    assert 'menuentry "Wiederherstellung / Recovery" --hotkey=r' in grub
    # Recovery für beide Kernel-Linien (bashclub-os#42): stable und aktuell (backports)
    assert grub.count("bashclub.mode=recovery") == 2 and isolinux.count("bashclub.mode=recovery") == 2
    assert 'menuentry "Wiederherstellung / Recovery – Kernel aktuell (backports)" --hotkey=w' in grub
    assert "menu label ^Wiederherstellung / Recovery" in isolinux
    tui = (ROOT / "iso/config/includes.chroot/usr/sbin/bashclub-installer-tui").read_text()
    assert tui.index("bashclub\\.mode=recovery") < tui.index("bashclub\\.config=")


def test_boot_menus_kernel_lines():
    """Zwei Kernel-Linien (bashclub-os#42): stable vorgewählt mit /live/vmlinuz,
    „neue Hardware“ mit /live/vmlinuz2 und bashclub.kernel=current, Einträge der
    Linie aktuell in Blöcken, die der ISO-Bau ohne ihren Kernel entfernt."""
    import re
    grub = (ROOT / "iso/bootloaders/grub.cfg").read_text()
    isolinux = (ROOT / "iso/bootloaders/live.cfg.in").read_text()
    for text, first in ((grub, 'menuentry "@PRODUCT_NAME@ installieren (Deutsch)"'), (isolinux, "label live-de\n")):
        assert text.index(first) < text.index("keyboard-layouts=de bashclub.kernel=current")
        blocks = re.findall(r"^# BACKPORTS-BEGIN\n(.*?)^# BACKPORTS-END\n", text, re.S | re.M)
        assert len(blocks) == 3 and all("/live/vmlinuz2" in b and "/live/initrd2.img" in b for b in blocks)
        rest = re.sub(r"^# BACKPORTS-BEGIN\n.*?^# BACKPORTS-END\n", "", text, flags=re.S | re.M)
        rest = "\n".join(line for line in rest.splitlines() if not line.lstrip().startswith("#"))
        assert "/live/vmlinuz2" not in rest and " bashclub.kernel=" not in rest and "@KERNEL_LIVE@" not in rest
        assert sum("bashclub.kernel=current" in b for b in blocks) == 2       # beide Installieren-Einträge
    assert "menu default" in isolinux.split("label live-de\n")[1].split("\nlabel ")[0]
    assert "Installieren – neue Hardware (Kernel aktuell, backports)" in grub
    # isolinux schneidet lange Zeilen ab (bashclub OS installieren - neue Hardware (Kernel aktuell,): kurz, ohne Produktnamen
    labels = [line.split("menu label ", 1)[1] for line in isolinux.splitlines() if "menu label " in line]
    assert "Installieren - ^neue Hardware (Kernel aktuell)" in labels
    assert all(len(label.replace("@PRODUCT_NAME@", "Havora Workspace").replace("^", "")) <= 57 for label in labels)
    isolinux.encode("cp437")                                              # isolinux kennt nur CP437


def test_live_system_has_no_ssh_by_default():
    hook = (ROOT / "iso/config/hooks/normal/9000-bashclub.hook.chroot").read_text()
    assert "systemctl mask ssh.service" in hook and "rm -f /etc/ssh/ssh_host_*" in hook
    live = (ROOT / "iso/config/includes.chroot/etc/ssh/sshd_config.d/90-bashclub-live.conf").read_text()
    assert "PasswordAuthentication no" in live and "DenyUsers user" in live


def test_bind_mounts_are_slaves_and_unbind_reverses(monkeypatch, tmp_path):
    """umount nach dem chroot darf nicht ins Live-System zurücklaufen (/dev/pts, /run)."""
    (tmp_path / "etc").mkdir()
    system = FakeSystem({("mountpoint", "-q"): (1, "", "")})
    recovery.bind(system, str(tmp_path), writable=False)
    for name in ("dev", "proc", "sys", "run"):
        assert system.ran("mount", "--rbind", f"/{name}", f"{tmp_path}/{name}")
        assert system.ran("mount", "--make-rslave", f"{tmp_path}/{name}")
    assert not any("--bind" in c for c in system.calls)
    system = FakeSystem()
    recovery.unbind(system, str(tmp_path))
    assert [c[-1] for c in system.calls if c[0] == "umount"] == [f"{tmp_path}/{n}" for n in ("run", "sys", "proc", "dev")]


def test_system_survives_output_that_is_not_utf8(tmp_path):
    """Journal und zpool history können ungültiges UTF-8 enthalten (VM-Test: Diagnose brach ab)."""
    code, out, _err = recovery.System(log=str(tmp_path / "log")).call(["sh", "-c", r"printf 'a\337b'"])
    assert code == 0 and out.startswith("a") and out.endswith("b")


def test_export_retries_after_unmounting_rest_and_names_holders():
    system = FakeSystem({("zpool", "list", "-H", "-o", "name,health"): "rpool\tONLINE\n",
                         ("zpool", "export", "rpool"): (1, "", "cannot export 'rpool': pool is busy"),
                         ("zfs", "mount"): "rpool/ROOT/debian\t/mnt\n"})
    failed = recovery.export_pools(system)
    assert system.ran("umount", "--recursive", "/mnt")
    assert failed and "pool is busy" in failed[0][1] and "rpool/ROOT/debian" in failed[0][1]


def test_cli_poweroff_forces_export_after_failure():
    system = FakeSystem({("zpool", "list", "-H", "-o", "name,health"): "rpool\tONLINE\n",
                         ("zpool", "export", "rpool"): (1, "", "pool is busy")})
    assert recovery.main(["poweroff"], system=system) == recovery.POWEROFF
    assert system.ran("zpool", "export", "-f", "rpool")


def test_import_uses_private_altroot_and_mounted_root_sees_zfs_on_top():
    system = FakeSystem({("mountpoint", "-q", "/mnt"): (1, "", "")})
    recovery.import_pool(system, "rpool")
    assert system.ran("mount", "-t", "tmpfs", "-o", "mode=0755,size=1m", "bashclub-recovery", "/mnt")
    assert system.calls.index(["mount", "--make-private", "/mnt"]) < system.calls.index(
        ["zpool", "import", "-N", "-R", "/mnt", "rpool"])
    stacked = FakeSystem({("findmnt",): "bashclub-recovery tmpfs\nrpool/ROOT/debian zfs\n"})
    assert recovery.mounted_root(stacked) == "rpool/ROOT/debian"
    assert recovery.mounted_root(FakeSystem({("findmnt",): "bashclub-recovery tmpfs\n"})) is None


# --- Mehrere Pools desselben Namens (Sicherung, Platte eines anderen Servers) ---

ZPOOL_IMPORT_TWICE = """   pool: rpool
     id: 111
  state: ONLINE
 config:

   pool: rpool
     id: 222
  state: ONLINE
 config:
"""


def twice_system(extra=None):
    return FakeSystem({
        ("zpool", "list", "-H", "-o", "name,health"): "", ("zpool", "import"): ZPOOL_IMPORT_TWICE,
        ("lsblk", "-Pnpo", "NAME,FSTYPE"): 'NAME="/dev/sda2" FSTYPE="zfs_member"\nNAME="/dev/sdc1" FSTYPE="zfs_member"\n',
        ("lsblk", "-Pnpo", "NAME,SIZE"): 'NAME="/dev/sda2" SIZE="15G"\nNAME="/dev/sdc1" SIZE="900G"\n',
        ("zdb", "-l", "/dev/sda2"): "    name: 'rpool'\n    pool_guid: 111\n    hostid: 2882400001\n    hostname: 'server'\n",
        ("zdb", "-l", "/dev/sdc1"): "    name: 'rpool'\n    pool_guid: 222\n    hostid: 1\n    hostname: 'alt'\n",
        ("zpool", "list", "-H", "-o", "name,guid"): "rpool\t222\n", **(extra or {})})


def test_import_by_guid_adopts_hostid_of_that_pool_and_returns_name():
    system = twice_system()
    assert recovery.import_pool(system, "222", readonly=True) == "rpool"
    assert system.ran("zgenhostid", "-f", "00000001")
    assert system.calls[-2] == ["zpool", "import", "-N", "-R", "/mnt", "-o", "readonly=on", "222"]


def test_menu_import_offers_guids_when_names_repeat():
    system = twice_system()
    ui = ScriptedUI(["222", "ro"])
    recovery.Menu(ui, system).do_import()
    assert ui.choices[0] == ["111", "222"]
    assert "GUID" in ui.texts[0]
    assert system.ran("zpool", "import", "-N", "-R", "/mnt", "-o", "readonly=on", "222")


def test_pool_choices_show_guid_devices_and_last_host():
    system = twice_system()
    choices = recovery.pool_choices(system, recovery.importable(system))
    assert choices[0] == ("111", "rpool  (ONLINE)  GUID 111  zuletzt: server  /dev/sda2 15G")
    assert "/dev/sdc1 900G" in choices[1][1]
    # Eindeutige Namen bleiben der Schlüssel
    single = FakeSystem({("zpool", "import"): ZPOOL_IMPORT})
    assert [key for key, _text in recovery.pool_choices(single, recovery.importable(single))] == ["rpool", "tank"]


def test_cli_import_by_guid_mounts_by_name():
    system = twice_system({("zpool", "get", "-H", "-o", "value", "bootfs", "rpool"): "rpool/ROOT/debian\n",
                           ("findmnt",): (1, "", "")})
    assert recovery.main(["import", "--readonly", "222"], system=system) == recovery.OK
    assert system.ran("zfs", "mount", "rpool/ROOT/debian")
