"""Assistent mit vorgegebenen Antworten (Attrappe statt whiptail)."""

import pytest
import yaml

from bashclub_install import wizard
from bashclub_install.cli import OK, USAGE, main
from conftest import TB, disk, ids


class ScriptedUI:
    def __init__(self, answers):
        self.answers = list(answers)
        self.messages, self.choices, self.texts = [], [], []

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

    def password(self, text):
        return self._next()

    def yesno(self, text):
        return self._next()

    def choose(self, text, options):
        self.texts.append(text)
        self.choices.append([k for k, _ in options])
        return self._next()

    def choose_many(self, text, options):
        self.texts.append(text)
        self.choices.append([k for k, _ in options])
        return self._next()


KEY = "ssh-ed25519 AAAAtest test"
PW = "geheim123"
REAL_HASH = wizard.hash_password


@pytest.fixture(autouse=True)
def fake_hash(monkeypatch):
    monkeypatch.setattr(wizard, "hash_password", lambda p: f"$6$test${p}")
    monkeypatch.setattr(wizard, "apply_keyboard", lambda layout: None)


def test_mirror_and_raidz2(disks, tmp_path):
    ui = ScriptedUI([
        "de",                                          # Tastatur
        "server",                                      # Hostname
        ids("nvme-A", "nvme-B"),                       # Boot-Pool (2 Platten: nur mirror, keine Frage)
        True, None, ids(*(f"ata-HDD{i}" for i in range(1, 7))), "raidz2", None,   # tank
        False,                                         # kein weiterer Pool
        True,                                          # DHCP
        None, PW, PW, KEY,
    ])
    cfg = wizard.run(ui, disks)
    assert cfg["pools"][0] == {"name": "rpool", "boot": True, "layout": "mirror", "disks": ids("nvme-A", "nvme-B")}
    assert cfg["pools"][1]["layout"] == "raidz2" and cfg["pools"][1]["mountpoint"] == "/tank"
    assert "wipe" not in cfg
    # Installationsmedium nie in der Auswahl; Boot-Platten für tank nicht mehr angeboten
    assert "/dev/disk/by-id/usb-Stick" not in ui.choices[1]
    assert "/dev/disk/by-id/nvme-A" not in ui.choices[2]
    assert "raidz2" in ui.choices[3] and "raidz1" in ui.choices[3]
    ok, text = wizard.summary(cfg, disks)
    assert ok and "Pool tank: raidz2" in text
    path = tmp_path / "install.yaml"
    wizard.save(cfg, path)
    assert yaml.safe_load(path.read_text())["pools"][1]["disks"] == cfg["pools"][1]["disks"]


def test_single_layout_chosen_automatically(disks):
    ui = ScriptedUI(["de", "h", ids("nvme-A"), False, True, None, PW, PW, KEY])
    assert wizard.run(ui, disks)["pools"][0]["layout"] == "single"
    # Die Regel steht über der Plattenauswahl
    assert "2 oder 3 → Mirror (automatisch)" in ui.texts[1]


def test_no_layout_asks_again(disks):
    # Erst keine Platte gewählt, dann eine
    ui = ScriptedUI(["de", "h", [], ids("nvme-A"), False, True, None, PW, PW, KEY])
    assert wizard.run(ui, disks)["pools"][0]["disks"] == ids("nvme-A")
    assert "kein passendes Layout" in ui.messages[0]


def test_used_disk_needs_confirmation(disks):
    # Nur das eingetippte Wort zählt, ein „ja“ oder leeres OK nicht
    for answer in ("", "ja", "löschen"):
        ui = ScriptedUI(["de", "h", ids("ata-Alt"), False, True, None, PW, PW, KEY, answer])
        with pytest.raises(wizard.Cancelled):
            wizard.run(ui, disks)
    ui = ScriptedUI(["de", "h", ids("ata-Alt"), False, True, None, PW, PW, KEY, "LÖSCHEN"])
    assert wizard.run(ui, disks)["wipe"] is True


def test_static_network(disks):
    ui = ScriptedUI(["de", "h", ids("nvme-A"), False, False, "192.168.10.5/24", "192.168.10.1", "9.9.9.9 1.1.1.1", None, PW, PW, KEY])
    cfg = wizard.run(ui, disks)
    assert cfg["network"] == {"dhcp": False, "address": "192.168.10.5/24", "gateway": "192.168.10.1",
                              "dns": ["9.9.9.9", "1.1.1.1"]}


def test_one_entry_per_physical_disk(disks):
    disks["/dev/disk/by-id/wwn-0xA"] = disk("wwn-0xA", 2 * TB, path="/dev/nvme-A")
    names = wizard.physical_disks(disks)
    assert "/dev/disk/by-id/nvme-A" in names and "/dev/disk/by-id/wwn-0xA" not in names


def test_cli_wizard(disks, tmp_path):
    ui = ScriptedUI(["de", "h", ids("nvme-A"), False, True, None, PW, PW, KEY])
    out = tmp_path / "x.yaml"
    assert main(["wizard", "--output", str(out)], discover=lambda: disks, ui=ui) == OK
    assert out.exists() and "Gespeichert" in ui.messages[-1]
    ui = ScriptedUI([wizard.Cancelled])
    assert main(["wizard", "--output", str(tmp_path / "y.yaml")], discover=lambda: disks, ui=ui) == USAGE
    assert not (tmp_path / "y.yaml").exists()


def test_boot_pool_never_offers_raidz(disks):
    ui = ScriptedUI(["de", "h", ids(*(f"ata-HDD{i}" for i in range(1, 5))), "raid10", False, True, None, PW, PW, KEY])
    cfg = wizard.run(ui, disks)
    assert ui.choices[2] == ["mirror", "raid10"] and cfg["pools"][0]["layout"] == "raid10"


def test_user_with_password_key_optional(disks):
    # Ohne Schlüssel: Benutzer mit Passwort, sudo
    ui = ScriptedUI(["de", "h", ids("nvme-A"), False, True, "thorsten", PW, PW, ""])
    cfg = wizard.run(ui, disks)
    assert cfg["users"] == [{"name": "thorsten", "password_hash": f"$6$test${PW}", "sudo": True}]
    assert "ssh_authorized_keys" not in cfg
    ok, _ = wizard.summary(cfg, disks)
    assert ok


def test_password_too_short_or_mismatch_asks_again(disks):
    ui = ScriptedUI(["de", "h", ids("nvme-A"), False, True, "root", "admin", "kurz", PW, "anders123", PW, PW, ""])
    cfg = wizard.run(ui, disks)
    assert cfg["users"][0]["name"] == "admin"
    assert [m for m in ui.messages if "Ungültiger Name" in m]
    assert [m for m in ui.messages if "zu kurz" in m] and [m for m in ui.messages if "stimmen nicht" in m]


def test_keys_from_url(disks):
    fetched = []

    def fetch(url):
        fetched.append(url)
        return "ssh-ed25519 AAAAone a\n\nssh-rsa AAAAtwo b\n"
    ui = ScriptedUI(["de", "h", ids("nvme-A"), False, True, None, PW, PW, "https://github.com/thorsten.keys"])
    cfg = wizard.run(ui, disks, fetch=fetch)
    assert fetched == ["https://github.com/thorsten.keys"]
    assert cfg["users"][0]["ssh_authorized_keys"] == ["ssh-ed25519 AAAAone a", "ssh-rsa AAAAtwo b"]


def test_not_a_key_asks_again(disks):
    ui = ScriptedUI(["de", "h", ids("nvme-A"), False, True, None, PW, PW, "hallo", KEY])
    cfg = wizard.run(ui, disks)
    assert cfg["users"][0]["ssh_authorized_keys"] == [KEY]
    assert "kein SSH-Schlüssel" in ui.messages[-1]



def test_hash_password_real():
    import shutil
    if not shutil.which("openssl"):
        pytest.skip("openssl fehlt")
    value = REAL_HASH("geheim123")
    assert value.startswith("$6$") and "geheim123" not in value


def test_keyboard_first_and_applied(disks):
    applied = []
    ui = ScriptedUI(["us", "h", ids("nvme-A"), False, True, None, PW, PW, ""])
    cfg = wizard.run(ui, disks, keyboard=applied.append)
    assert applied == ["us"] and cfg["keyboard"] == "us"
    assert ui.choices[0] == ["de", "us", "ch"]
