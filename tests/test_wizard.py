"""Assistent mit vorgegebenen Antworten (Attrappe statt whiptail)."""

import pytest
import yaml

from bashclub_install import wizard
from bashclub_install.cli import OK, USAGE, main
from conftest import TB, disk, ids


class ScriptedUI:
    def __init__(self, answers):
        self.answers = list(answers)
        self.messages, self.choices = [], []

    def _next(self):
        answer = self.answers.pop(0)
        if answer is wizard.Cancelled:
            raise wizard.Cancelled()
        return answer

    def message(self, text):
        self.messages.append(text)

    def ask(self, text, default=""):
        answer = self._next()
        return default if answer is None else answer

    def yesno(self, text):
        return self._next()

    def choose(self, text, options):
        self.choices.append([k for k, _ in options])
        return self._next()

    def choose_many(self, text, options):
        self.choices.append([k for k, _ in options])
        return self._next()


KEY = "ssh-ed25519 AAAAtest test"


def test_mirror_and_raidz2(disks, tmp_path):
    ui = ScriptedUI([
        "server",                                      # Hostname
        ids("nvme-A", "nvme-B"),                       # Boot-Pool (2 Platten: nur mirror, keine Frage)
        True, None, ids(*(f"ata-HDD{i}" for i in range(1, 7))), "raidz2", None,   # tank
        False,                                         # kein weiterer Pool
        True,                                          # DHCP
        KEY,
    ])
    cfg = wizard.run(ui, disks)
    assert cfg["pools"][0] == {"name": "rpool", "boot": True, "layout": "mirror", "disks": ids("nvme-A", "nvme-B")}
    assert cfg["pools"][1]["layout"] == "raidz2" and cfg["pools"][1]["mountpoint"] == "/tank"
    assert "wipe" not in cfg
    # Installationsmedium nie in der Auswahl; Boot-Platten für tank nicht mehr angeboten
    assert "/dev/disk/by-id/usb-Stick" not in ui.choices[0]
    assert "/dev/disk/by-id/nvme-A" not in ui.choices[1]
    assert "raidz2" in ui.choices[2] and "raidz1" in ui.choices[2]
    ok, text = wizard.summary(cfg, disks)
    assert ok and "Pool tank: raidz2" in text
    path = tmp_path / "install.yaml"
    wizard.save(cfg, path)
    assert yaml.safe_load(path.read_text())["pools"][1]["disks"] == cfg["pools"][1]["disks"]


def test_single_layout_chosen_automatically(disks):
    ui = ScriptedUI(["h", ids("nvme-A"), False, True, KEY])
    assert wizard.run(ui, disks)["pools"][0]["layout"] == "single"


def test_no_layout_asks_again(disks):
    # Erst keine Platte gewählt, dann eine
    ui = ScriptedUI(["h", [], ids("nvme-A"), False, True, KEY])
    assert wizard.run(ui, disks)["pools"][0]["disks"] == ids("nvme-A")
    assert "kein passendes Layout" in ui.messages[0]


def test_used_disk_needs_confirmation(disks):
    ui = ScriptedUI(["h", ids("ata-Alt"), False, True, KEY, False])
    with pytest.raises(wizard.Cancelled):
        wizard.run(ui, disks)
    ui = ScriptedUI(["h", ids("ata-Alt"), False, True, KEY, True])
    assert wizard.run(ui, disks)["wipe"] is True


def test_static_network(disks):
    ui = ScriptedUI(["h", ids("nvme-A"), False, False, "192.168.10.5/24", "192.168.10.1", "9.9.9.9 1.1.1.1", KEY])
    cfg = wizard.run(ui, disks)
    assert cfg["network"] == {"dhcp": False, "address": "192.168.10.5/24", "gateway": "192.168.10.1",
                              "dns": ["9.9.9.9", "1.1.1.1"]}


def test_one_entry_per_physical_disk(disks):
    disks["/dev/disk/by-id/wwn-0xA"] = disk("wwn-0xA", 2 * TB, path="/dev/nvme-A")
    names = wizard.physical_disks(disks)
    assert "/dev/disk/by-id/nvme-A" in names and "/dev/disk/by-id/wwn-0xA" not in names


def test_cli_wizard(disks, tmp_path):
    ui = ScriptedUI(["h", ids("nvme-A"), False, True, KEY])
    out = tmp_path / "x.yaml"
    assert main(["wizard", "--output", str(out)], discover=lambda: disks, ui=ui) == OK
    assert out.exists() and "Gespeichert" in ui.messages[-1]
    ui = ScriptedUI([wizard.Cancelled])
    assert main(["wizard", "--output", str(tmp_path / "y.yaml")], discover=lambda: disks, ui=ui) == USAGE
    assert not (tmp_path / "y.yaml").exists()


def test_boot_pool_never_offers_raidz(disks):
    ui = ScriptedUI(["h", ids(*(f"ata-HDD{i}" for i in range(1, 5))), "raid10", False, True, KEY])
    cfg = wizard.run(ui, disks)
    assert ui.choices[1] == ["mirror", "raid10"] and cfg["pools"][0]["layout"] == "raid10"
