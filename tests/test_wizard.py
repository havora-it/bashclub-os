"""Assistent mit vorgegebenen Antworten (Attrappe statt whiptail)."""

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from bashclub_install import cli, i18n, network, regions, secureboot, wizard
from bashclub_install.cli import OK, SHELL, USAGE, boot_language, main
from conftest import ids

ROOT = Path(__file__).resolve().parent.parent
BACK = wizard.Back


class ScriptedUI:
    def __init__(self, answers):
        self.answers = list(answers)
        self.messages, self.choices, self.texts, self.defaults = [], [], [], []
        self.infos, self.selected, self.yesno_labels = [], [], []

    def _next(self):
        answer = self.answers.pop(0)
        if answer in (wizard.Cancelled, wizard.Back):
            raise answer()
        return answer

    def message(self, text):
        self.messages.append(text)

    def info(self, text):
        self.infos.append(text)

    def ask(self, text, default=""):
        self.texts.append(text)
        answer = self._next()
        return default if answer is None else answer

    def password(self, text):
        self.texts.append(text)
        return self._next()

    def yesno(self, text, default_no=False, yes=None, no=None):
        self.texts.append(text)
        self.yesno_labels.append((yes, no))
        answer = self._next()
        return (not default_no) if answer is None else answer

    def choose(self, text, options, default=None):
        self.texts.append(text)
        self.choices.append([k for k, _ in options])
        self.defaults.append(default)
        answer = self._next()
        return default if answer is None else answer

    def choose_many(self, text, options, selected=()):
        self.texts.append(text)
        self.choices.append([k for k, _ in options])
        self.selected.append(list(selected))
        answer = self._next()
        return list(selected) if answer is None else answer


PW = "geheim123"
REAL_HASH = wizard.hash_password
# Sprache, Land, Zeitzone, Tastatur jeweils mit der Vorauswahl; Rechnername, Domain (Vorschlag: keine)
REGION = [None, None, None, None, "h", None]
# Netz: DHCP behalten (Vorauswahl), Benutzer admin mit Passwort
# Updates: Vorschlag (automatisch, Neustart bei Bedarf), Uhrzeit des Neustarts übernommen (Updates stündlich)
UPDATES = [None, None]
ACCESS = [None, None, PW, PW, *UPDATES]
MAC = "52:54:00:12:34:56"


class FakeNet:
    """Live-System mit NetworkManager: eine Karte, die per DHCP eine Adresse bekommt."""

    def __init__(self, nics=None, problems=(), errors=(), networks=()):
        self.nics = nics if nics is not None else [
            network.Interface("enp1s0", MAC, "virtio_net", True, ["10.0.0.7/24"], "10.0.0.1")]
        self.problems, self.errors, self.networks = list(problems), list(errors), list(networks)
        self.connected = []
        self.dhcp_domain = ""

    def domain(self):
        return self.dhcp_domain

    def interfaces(self):
        return self.nics

    def dns(self, name):
        return ["10.0.0.1"]

    def scan(self, name):
        return self.networks

    def connect(self, nic, net):
        self.connected.append((nic.name, net))
        return self.errors.pop(0) if self.errors else ""

    def refresh(self, nic):
        error = self.connected and self.connected[-1][1].get("wifi", {}).get("psk") == "falsch"
        return network.Interface(nic.name, nic.mac, nic.driver, nic.carrier, [] if error else nic.addresses,
                                 nic.gateway, nic.kind)

    def probe(self, gateway):
        return self.problems.pop(0) if self.problems else []


@pytest.fixture(autouse=True)
def fakes(monkeypatch):
    monkeypatch.setattr(wizard, "hash_password", lambda p: f"$6$test${p}")
    monkeypatch.setattr(wizard, "apply_keyboard", lambda layout: None)
    monkeypatch.setattr(network, "Live", FakeNet)
    yield
    i18n.set_language("de")


def test_full_run_defaults_german(disks, tmp_path):
    ui = ScriptedUI([
        *REGION, *ACCESS,
        ids("nvme-A", "nvme-B"),                       # Boot-Pool (2 Platten: nur mirror, keine Frage)
        True, None, ids(*(f"ata-HDD{i}" for i in range(1, 7))), "raidz2", None,   # tank
        False,                                         # kein weiterer Pool
    ])
    cfg = wizard.run(ui, disks)
    assert (cfg["language"], cfg["country"], cfg["timezone"], cfg["keyboard"]) == ("de", "DE", "Europe/Berlin", "de")
    assert cfg["users"] == [{"name": "admin", "password_hash": f"$6$test${PW}", "sudo": True}]
    assert cfg["pools"][0] == {"name": "rpool", "boot": True, "layout": "mirror", "disks": ids("nvme-A", "nvme-B")}
    assert cfg["pools"][1]["layout"] == "raidz2" and cfg["pools"][1]["mountpoint"] == "/tank"
    assert cfg["network"] == {"dhcp": True, "mac": MAC}
    assert "wipe" not in cfg and "ssh_authorized_keys" not in cfg
    # Reihenfolge: Sprache, Land, Zeitzone, Tastatur, Netz, Boot-Platten, Datenpool-Platten
    assert ui.defaults[:4] == ["de", "DE", "Europe/Berlin", "de"]
    assert ui.choices[4] == ["dhcp", "static"]                        # DHCP-Werte gezeigt, Vorauswahl behalten
    assert "10.0.0.7/24" in ui.texts[6] and "10.0.0.1" in ui.texts[6]
    assert ui.choices[5] == ["window", "asap", "never", "off"] and ui.defaults[5] == "window"   # Updates
    assert cfg["updates"] == {"auto": True, "reboot": "window", "time": "hourly", "reboot_time": "04:30"}
    assert "/dev/disk/by-id/usb-Stick" not in ui.choices[6]          # Installationsmedium nie angeboten
    assert "/dev/disk/by-id/nvme-A" not in ui.choices[7]             # Boot-Platten nicht mehr für tank
    assert "raidz2" in ui.choices[8] and "raidz1" in ui.choices[8]
    assert "2 oder 3 → Mirror (automatisch)" in next(t for t in ui.texts if t.startswith("Boot-Pool"))
    ok, text = wizard.summary(cfg, disks)
    assert ok and "Pool tank: raidz2" in text and "Zeitzone: Europe/Berlin" in text
    assert f"Netz: DHCP ({MAC})" in text
    assert "Updates: stündlich, Neustart bei Bedarf um 04:30" in text
    path = tmp_path / "install.yaml"
    wizard.save(cfg, path)
    assert yaml.safe_load(path.read_text())["pools"][1]["disks"] == cfg["pools"][1]["disks"]


def test_country_sets_suggestions(disks):
    applied = []
    ui = ScriptedUI(["fr", "LU", None, None, "h", None, *ACCESS, ids("nvme-A"), False])
    cfg = wizard.run(ui, disks, keyboard=applied.append)
    assert cfg["timezone"] == "Europe/Luxembourg" and cfg["keyboard"] == "ch(fr)" and applied == ["ch(fr)"]
    assert ui.defaults[1] == "FR"                                     # Land passend zur Sprache vorgeschlagen
    assert ui.choices[3][0] == "ch(fr)"                               # Tastatur des Landes zuerst
    assert set(ui.choices[1]) == set(regions.COUNTRIES)


def test_timezone_other(disks):
    # In der Liste „Andere“ zurück → wieder die Zeitzonen des Landes
    ui = ScriptedUI([None, "PT", wizard.OTHER, BACK, wizard.OTHER, "Europe/Dublin", None, "h", None, *ACCESS,
                     ids("nvme-A"), False])
    cfg = wizard.run(ui, disks)
    assert cfg["timezone"] == "Europe/Dublin"
    assert ui.choices[2] == ["Europe/Lisbon", "Atlantic/Madeira", "Atlantic/Azores", wizard.OTHER]


def test_language_switches_texts(disks):
    if not shutil.which("msgfmt"):
        pytest.skip("msgfmt fehlt")
    subprocess.run(["sh", str(ROOT / "po" / "build.sh")], check=True)
    ui = ScriptedUI(["en", None, None, None, "h", None, *ACCESS, ids("nvme-A"), False])
    cfg = wizard.run(ui, disks)
    assert cfg["language"] == "en" and cfg["country"] == "GB" and cfg["keyboard"] == "gb"
    assert any(t.startswith("Country") for t in ui.texts)
    assert ui.texts[0].endswith("Sprache / Language:")


def test_hostname_checked(disks):
    ui = ScriptedUI([None, None, None, None, "Mein_Server", "srv-1", None, *ACCESS, ids("nvme-A"), False])
    assert wizard.run(ui, disks)["hostname"] == "srv-1"
    assert "Ungültiger Rechnername" in ui.messages[0]


def test_hostname_with_domain(disks):
    # srv1.firma.de im Rechnernamen: aufgeteilt, Domain im nächsten Schritt vorbelegt
    ui = ScriptedUI([None, None, None, None, "Srv1.Firma.de", None, *ACCESS, ids("nvme-A"), False])
    cfg = wizard.run(ui, disks)
    assert (cfg["hostname"], cfg["domain"]) == ("srv1", "firma.de")
    assert "srv1.<Domain>" in ui.texts[5]
    ok, text = wizard.summary(cfg, disks)
    assert ok and "Rechnername: srv1.firma.de ·" in text


def test_domain_checked_and_optional(disks):
    ui = ScriptedUI([None, None, None, None, "srv1", "firma..de", "Firma.DE.", *ACCESS, ids("nvme-A"), False])
    assert wizard.run(ui, disks)["domain"] == "firma.de"
    assert "Ungültige Domain" in ui.messages[0]
    # Leer: keine Domain, Zusammenfassung nur mit dem Kurznamen
    cfg = wizard.run(ScriptedUI([*REGION, *ACCESS, ids("nvme-A"), False]), disks)
    assert cfg["domain"] == "" and "Rechnername: h ·" in wizard.summary(cfg, disks)[1]


@pytest.mark.parametrize("dhcp,suggested", [("firma.lan", "firma.lan"), ("fritz.box", "fritz.box"),
                                            ("local", ""), ("büro.local", ""), ("", "")])
def test_domain_suggested_from_dhcp(disks, dhcp, suggested):
    net = FakeNet()
    net.dhcp_domain = dhcp
    ui = ScriptedUI([*REGION, *ACCESS, ids("nvme-A"), False])
    cfg = wizard.run(ui, disks, net=net)
    assert cfg["domain"] == suggested


def test_single_layout_chosen_automatically(disks):
    ui = ScriptedUI([*REGION, *ACCESS, ids("nvme-A"), False])
    assert wizard.run(ui, disks)["pools"][0]["layout"] == "single"


def test_no_layout_asks_again(disks):
    # Erst keine Platte gewählt, dann eine
    ui = ScriptedUI([*REGION, *ACCESS, [], ids("nvme-A"), False])
    assert wizard.run(ui, disks)["pools"][0]["disks"] == ids("nvme-A")
    assert "kein passendes Layout" in ui.messages[0]


def test_used_disk_needs_confirmation(disks):
    # Nur das eingetippte Wort zählt; sonst erneut fragen, Zurück führt zu den Datenpools
    ui = ScriptedUI([*REGION, *ACCESS, ids("ata-Alt"), False, "", "ja", BACK, False, "LÖSCHEN"])
    assert wizard.run(ui, disks)["wipe"] is True
    assert len([m for m in ui.messages if "Nicht bestätigt" in m]) == 2
    ui = ScriptedUI([*REGION, *ACCESS, ids("ata-Alt"), False, "LOSCHEN"])   # auch ohne Ö (US-Tastatur)
    assert wizard.run(ui, disks)["wipe"] is True


def test_back_keeps_values(disks):
    # Land FR, bei der Zeitzone zurück zum Land (Vorauswahl bleibt); beim
    # Benutzer zurück zum Netz; beim Layout zurück zur Plattenauswahl (vorausgewählt)
    hdds = ids(*(f"ata-HDD{i}" for i in range(1, 5)))
    ui = ScriptedUI([None, "FR", BACK, None, None, None, "h", None, None, BACK, None, "bob", PW, PW, *UPDATES,
                     hdds, BACK, None, "raid10", False])
    cfg = wizard.run(ui, disks)
    assert ui.defaults[2] == "Europe/Paris" and ui.defaults[3] == "FR"
    assert cfg["country"] == "FR" and cfg["users"][0]["name"] == "bob"
    assert ui.selected[-1] == hdds and cfg["pools"][0] == {"name": "rpool", "boot": True, "layout": "raid10",
                                                          "disks": hdds}


def test_back_on_first_step_cancels(disks):
    with pytest.raises(wizard.Cancelled):
        wizard.run(ScriptedUI([BACK]), disks)


def test_state_survives_restart(disks):
    state = {}
    with pytest.raises(wizard.Cancelled):
        wizard.run(ScriptedUI(["fr", "BE", None, None, "srv", None, None, "bob", PW, PW, *UPDATES, ids("nvme-A"), *[BACK] * 12]),
                   disks, state=state)
    # Neuer Durchlauf: alles vorbelegt, leeres Passwort behält das bisherige
    ui = ScriptedUI([None] * 7 + [None, "", *UPDATES, None, False])
    cfg = wizard.run(ui, disks, state=state)
    assert (cfg["language"], cfg["country"], cfg["hostname"]) == ("fr", "BE", "srv")
    assert cfg["users"] == [{"name": "bob", "password_hash": f"$6$test${PW}", "sudo": True}]
    assert cfg["pools"][0]["disks"] == ids("nvme-A")
    keep = i18n._("Leer lassen: bisheriges Passwort behalten.")           # Assistent läuft auf Französisch
    assert any(keep in t for t in ui.texts)


def test_data_pool_back_restarts_with_values(disks):
    hdds = ids("ata-HDD1", "ata-HDD2")
    ui = ScriptedUI([*REGION, *ACCESS, ids("nvme-A"), True, "daten", hdds, BACK,
                     True, None, None, None, False])
    cfg = wizard.run(ui, disks)
    assert cfg["pools"][1] == {"name": "daten", "layout": "mirror", "disks": hdds, "mountpoint": "/daten"}


def test_summary_step(disks):
    ui = ScriptedUI([*REGION, *ACCESS, ids("nvme-A"), False, False, False, True])
    cfg = wizard.run(ui, disks, confirm=True)
    assert cfg["pools"][0]["disks"] == ids("nvme-A")
    assert ui.yesno_labels[-1] == ("Installieren", "Zurück")


def test_static_network(disks):
    net = FakeNet()
    # Ungültige Adresse (ohne Präfix) wird abgewiesen, dann gültige Werte
    ui = ScriptedUI([*REGION, "static", "192.168.10.5", None, None, "192.168.10.5/24", "192.168.10.1",
                     "9.9.9.9 1.1.1.1", None, PW, PW, *UPDATES, ids("nvme-A"), False])
    cfg = wizard.run(ui, disks, net=net)
    static = {"dhcp": False, "mac": MAC, "address": "192.168.10.5/24", "gateway": "192.168.10.1",
              "dns": ["9.9.9.9", "1.1.1.1"]}
    assert cfg["network"] == static
    assert "Präfix fehlt" in ui.messages[0]
    assert net.connected == [("enp1s0", {"dhcp": True, "mac": MAC}), ("enp1s0", static)]
    ok, text = wizard.summary(cfg, disks)
    assert ok and "192.168.10.5/24, Gateway 192.168.10.1, DNS 9.9.9.9 1.1.1.1" in text


def test_static_network_prefilled_from_dhcp(disks):
    ui = ScriptedUI([*REGION, "static", None, None, None, None, PW, PW, *UPDATES, ids("nvme-A"), False])
    cfg = wizard.run(ui, disks)
    assert cfg["network"] == {"dhcp": False, "mac": MAC, "address": "10.0.0.7/24", "gateway": "10.0.0.1",
                              "dns": ["10.0.0.1"]}


def test_network_problem_asks_again(disks):
    # Feste Adresse, Gateway antwortet nicht → anders einstellen → zurück zur
    # festen Adresse (Werte vorbelegt) → mit anderem Gateway
    net = FakeNet(problems=[["Gateway 10.0.0.9 antwortet nicht auf ping."]])
    ui = ScriptedUI([*REGION, "static", None, "10.0.0.9", None, True, None, "10.0.0.1", None,
                     None, PW, PW, *UPDATES, ids("nvme-A"), False])
    cfg = wizard.run(ui, disks, net=net)
    assert cfg["network"]["gateway"] == "10.0.0.1"
    assert any("10.0.0.9 antwortet nicht" in t for t in ui.texts)


def test_network_problem_continue_anyway(disks):
    net = FakeNet(problems=[["nicht erreichbar"]])
    ui = ScriptedUI([*REGION, None, False, None, PW, PW, *UPDATES, ids("nvme-A"), False])
    assert wizard.run(ui, disks, net=net)["network"] == {"dhcp": True, "mac": MAC}


def test_network_choose_card_and_no_lease(disks):
    nics = [network.Interface("eno1", "aa:aa:aa:aa:aa:01", "igb", False),
            network.Interface("eno2", "aa:aa:aa:aa:aa:02", "r8169", True)]
    net = FakeNet(nics, errors=["Zeitüberschreitung (DHCP)", "Zeitüberschreitung (DHCP)"])
    # Ohne Lease: Vorauswahl feste Adresse; erst „erneut prüfen“, dann fest einstellen
    ui = ScriptedUI([*REGION, None, wizard.RETRY, None, "192.168.1.9/24", "", "1.1.1.1",
                     None, PW, PW, *UPDATES, ids("nvme-A"), False])
    cfg = wizard.run(ui, disks, net=net)
    assert ui.choices[4] == ["eno1", "eno2"] and ui.defaults[4] == "eno2"     # Karte mit Link vorgewählt
    assert ui.choices[5] == ["static", wizard.RETRY] and "Zeitüberschreitung" in ui.texts[7]
    assert cfg["network"] == {"dhcp": False, "mac": "aa:aa:aa:aa:aa:02", "address": "192.168.1.9/24",
                              "gateway": "", "dns": ["1.1.1.1"]}
    assert [c[0] for c in net.connected] == ["eno2", "eno2", "eno2"]


def test_no_network_card(disks):
    ui = ScriptedUI([*REGION, None, PW, PW, *UPDATES, ids("nvme-A"), False])
    assert wizard.run(ui, disks, net=FakeNet([]))["network"] == {"dhcp": True}
    assert "Keine Netzwerkkarte" in ui.messages[0]


def test_wifi(disks):
    wlan = network.Interface("wlp2s0", "aa:bb:cc:dd:ee:ff", "iwlwifi", False, ["192.168.178.20/24"],
                             "192.168.178.1", network.WIFI)
    networks = [network.Network("Heim", 80, "WPA2"), network.Network("Gast", 40, "--")]
    net = FakeNet([wlan], networks=networks)
    # Zu kurzes Passwort → erneut; dann richtig; DHCP behalten
    ui = ScriptedUI([*REGION, "Heim", "kurz", "geheimwlan", None, None, PW, PW, *UPDATES, ids("nvme-A"), False])
    cfg = wizard.run(ui, disks, net=net)
    psk = network.wpa_psk("Heim", "geheimwlan")
    assert cfg["network"] == {"dhcp": True, "mac": "aa:bb:cc:dd:ee:ff", "wifi": {"ssid": "Heim", "psk": psk}}
    assert ui.choices[4] == ["Heim", "Gast", wizard.HIDDEN, wizard.RESCAN]
    assert "8 bis 63" in ui.messages[0] and "geheimwlan" not in str(cfg)
    ok, text = wizard.summary(cfg, disks)
    assert ok and "WLAN Heim" in text


def test_wifi_open_network(disks):
    wlan = network.Interface("wlp2s0", "aa:bb:cc:dd:ee:ff", "iwlwifi", False, ["192.168.178.20/24"],
                             "192.168.178.1", network.WIFI)
    net = FakeNet([wlan], networks=[network.Network("Gast", 40, "--")], errors=["Secrets were required"])
    ui = ScriptedUI([*REGION, "Gast", None, None, PW, PW, *UPDATES, ids("nvme-A"), False])
    cfg = wizard.run(ui, disks, net=net)
    assert cfg["network"]["wifi"] == {"ssid": "Gast"}
    assert ui.choices[5] == ["dhcp", "static"] and not any("Passwort" in t for t in ui.texts[:6])


def test_one_entry_per_physical_disk(disks):
    from conftest import TB, disk
    disks["/dev/disk/by-id/wwn-0xA"] = disk("wwn-0xA", 2 * TB, path="/dev/nvme-A")
    names = wizard.physical_disks(disks)
    assert "/dev/disk/by-id/nvme-A" in names and "/dev/disk/by-id/wwn-0xA" not in names


def test_cli_wizard(disks, tmp_path):
    ui = ScriptedUI([*REGION, *ACCESS, ids("nvme-A"), False])
    out = tmp_path / "x.yaml"
    assert main(["wizard", "--output", str(out)], discover=lambda: disks, ui=ui) == OK
    assert out.exists() and "Gespeichert" in ui.messages[-1]
    ui = ScriptedUI([BACK])
    assert main(["wizard", "--output", str(tmp_path / "y.yaml")], discover=lambda: disks, ui=ui) == USAGE
    assert not (tmp_path / "y.yaml").exists()


def test_boot_pool_never_offers_raidz(disks):
    ui = ScriptedUI([*REGION, *ACCESS, ids(*(f"ata-HDD{i}" for i in range(1, 5))), "raid10", False])
    cfg = wizard.run(ui, disks)
    assert ui.choices[7] == ["mirror", "raid10"] and cfg["pools"][0]["layout"] == "raid10"


def test_password_too_short_or_mismatch_asks_again(disks):
    ui = ScriptedUI([*REGION, None, "root", "admin", "kurz", PW, "anders123", PW, PW, *UPDATES, ids("nvme-A"), False])
    cfg = wizard.run(ui, disks)
    assert cfg["users"][0]["name"] == "admin"
    assert [m for m in ui.messages if "Ungültiger Name" in m]
    assert [m for m in ui.messages if "zu kurz" in m] and [m for m in ui.messages if "stimmen nicht" in m]


def test_hash_password_real():
    if not shutil.which("openssl"):
        pytest.skip("openssl fehlt")
    value = REAL_HASH("geheim123")
    assert value.startswith("$6$") and "geheim123" not in value


def test_boot_language(tmp_path):
    cmdline = tmp_path / "cmdline"
    cmdline.write_text("boot=live locales=fr_FR.UTF-8 keyboard-layouts=fr\n")
    assert boot_language(cmdline) == "fr"
    cmdline.write_text("boot=live locales=sv_SE.UTF-8\n")             # nicht übersetzt → Deutsch
    assert boot_language(cmdline) == "de"
    assert boot_language(tmp_path / "fehlt") == "de"


def READY(ui):
    return secureboot.READY


class FakeRunner:
    def __init__(self, log):
        self.log = log


def test_tui_installs_after_confirmation(disks, tmp_path, monkeypatch):
    installed = []
    monkeypatch.setattr(cli.install, "install", lambda cfg, *a, **kw: installed.append(cfg))
    args = cli.parser().parse_args(["tui", "--packages", "p", "--log", str(tmp_path / "log"),
                                    "--output", str(tmp_path / "run" / "install.yaml")])
    # „Zurück“ in der Zusammenfassung → Frage nach Datenpools erneut, dann „Installieren“
    ui = ScriptedUI([*REGION, *ACCESS, ids("nvme-A"), False, False, False, True])
    assert cli.tui(args, lambda: disks, ui, runner_factory=FakeRunner, language="de", sb_check=READY) == OK
    assert len(installed) == 1 and installed[0]["timezone"] == "Europe/Berlin"
    assert (tmp_path / "run" / "install.yaml").exists()
    assert "Installation abgeschlossen" in ui.messages[-1]
    assert ui.yesno_labels[-1] == ("Installieren", "Zurück") and "Pool rpool" in ui.messages[-2]


def test_tui_cancel_gives_shell_or_keeps_values(disks, tmp_path, monkeypatch):
    args = cli.parser().parse_args(["tui", "--packages", "p"])
    ui = ScriptedUI([BACK, False])                                   # Zurück im ersten Schritt, dann Shell
    assert cli.tui(args, lambda: disks, ui, language="de", sb_check=READY) == SHELL
    # Abbruch nach der Sprache, zurück in den Assistenten: Werte bleiben
    installed = []
    monkeypatch.setattr(cli.install, "install", lambda cfg, *a, **kw: installed.append(cfg))
    args = cli.parser().parse_args(["tui", "--packages", "p", "--log", str(tmp_path / "log"),
                                    "--output", str(tmp_path / "i.yaml")])
    ui = ScriptedUI(["fr", BACK, BACK, True, None, *([None] * 3), "h", None, *ACCESS, ids("nvme-A"), False, True])
    assert cli.tui(args, lambda: disks, ui, runner_factory=FakeRunner, language="de", sb_check=READY) == OK
    assert installed[0]["language"] == "fr" and ui.defaults[2] == "fr"


class FakeRun:
    """Attrappe für subprocess.run: Antworten je Befehl, merkt sich Aufrufe."""

    def __init__(self, modprobe=1, sb="SecureBoot enabled\n", enrolled="is not enrolled\n", imported=0):
        self.calls, self.answers = [], {"modprobe": (modprobe, ""), "--sb-state": (0, sb),
                                         "--test-key": (0, enrolled), "--import": (imported, ""),
                                         "--revoke-import": (0, "")}

    def __call__(self, argv, input=None, **kw):
        self.calls.append((argv, input))
        key = argv[0] if argv[0] == "modprobe" else argv[1]
        rc, out = self.answers[key]
        return subprocess.CompletedProcess(argv, rc, out, "Fehler" if rc else "")


@pytest.fixture(autouse=True)
def mok_not_skipped(monkeypatch):
    monkeypatch.setattr(secureboot, "skipped", False)


@pytest.fixture
def uefi(tmp_path):
    """UEFI mit shim im Startweg (MokListRT vorhanden) und Zertifikat."""
    efi = tmp_path / "efi"
    (efi / "efivars").mkdir(parents=True)
    moklist = efi / "efivars" / "MokListRT"
    moklist.write_bytes(b"x")
    cert = tmp_path / "mok.der"
    cert.write_bytes(b"x")
    return {"efi": efi, "moklist": moklist, "cert": cert}


def test_secureboot_bios_or_enrolled_needs_nothing(uefi, tmp_path):
    bios = {**uefi, "efi": tmp_path / "keine-efi"}
    assert secureboot.check(ScriptedUI([]), run=FakeRun(modprobe=0), **bios) == secureboot.READY
    run = FakeRun(modprobe=0, enrolled="is already enrolled\n")
    assert secureboot.check(ScriptedUI([]), run=run, **uefi) == secureboot.READY
    assert not any(c[0][:2] == ["mokutil", "--import"] for c in run.calls)


@pytest.mark.parametrize("sb", ["SecureBoot enabled\n", "SecureBoot disabled\nPlatform is in Setup Mode\n"])
def test_secureboot_key_offered(uefi, sb):
    # Angeboten auch bei ausgeschaltetem Secure Boot / Setup Mode (2026-10-24)
    run = FakeRun(modprobe=0 if "disabled" in sb else 1, sb=sb)
    ui = ScriptedUI([True])
    assert secureboot.check(ui, run=run, **uefi) == secureboot.REBOOT
    argv, stdin = run.calls[-1]
    assert argv == ["mokutil", "--import", str(uefi["cert"])] and stdin == "bashclub\nbashclub\n"
    assert "Enroll MOK" in ui.texts[0]
    assert ("später eingeschaltet" in ui.texts[0]) == ("disabled" in sb)
    assert not secureboot.skipped


def test_secureboot_on_key_mandatory(uefi):
    # Secure Boot an: ohne Schlüssel lädt ZFS nicht → abgelehnt = Shell
    ui = ScriptedUI([False])
    assert secureboot.check(ui, run=FakeRun(), **uefi) == secureboot.SHELL
    assert ui.yesno_labels == [(None, None)] and "Shell" in ui.texts[0]


def test_secureboot_off_continue_without_key(uefi):
    """bashclub-os#48 (netcup: Firmware ohne Secure Boot): „Ohne Schlüssel
    weiter“ installiert, Hinweis auf bashclub-mok-enroll, kein erneutes Vormerken."""
    run = FakeRun(modprobe=0, sb="SecureBoot disabled\n")
    ui = ScriptedUI([False])
    assert secureboot.check(ui, run=run, **uefi) == secureboot.READY
    assert ui.yesno_labels == [("Einschreiben", "Ohne Schlüssel weiter")]
    assert "bashclub-mok-enroll" in ui.texts[0] and "bashclub-mok-enroll" in ui.messages[0]
    assert not any(c[0][:2] == ["mokutil", "--import"] for c in run.calls)
    assert ["mokutil", "--revoke-import"] in [c[0] for c in run.calls]
    assert secureboot.skipped
    # Modul lädt trotzdem nicht: Shell mit Hinweis
    assert secureboot.check(ScriptedUI([False]), run=FakeRun(sb="SecureBoot disabled\n"), **uefi) == secureboot.SHELL


def test_secureboot_without_shim_warns_and_continues(uefi):
    uefi["moklist"].unlink()
    ui = ScriptedUI([])
    assert secureboot.check(ui, run=FakeRun(modprobe=0, sb="SecureBoot disabled\n"), **uefi) == secureboot.READY
    assert "bashclub-mok-enroll" in ui.messages[0]
    assert secureboot.check(ScriptedUI([]), run=FakeRun(), **uefi) == secureboot.SHELL     # Modul lädt nicht


def test_secureboot_import_fails(uefi):
    ui = ScriptedUI([True])
    assert secureboot.check(ui, run=FakeRun(imported=1), **uefi) == secureboot.SHELL
    assert "Vormerken fehlgeschlagen" in ui.messages[0]
    assert not secureboot.skipped


def test_secureboot_off_import_fails_continues(uefi):
    ui = ScriptedUI([True])
    run = FakeRun(modprobe=0, sb="SecureBoot disabled\n", imported=1)
    assert secureboot.check(ui, run=run, **uefi) == secureboot.READY
    assert "Vormerken fehlgeschlagen" in ui.messages[0] and "bashclub-mok-enroll" in ui.messages[0]
    assert secureboot.skipped


def _imported(run):
    return any(c[0][:2] == ["mokutil", "--import"] for c in run.calls)


@pytest.mark.parametrize("sb", ["SecureBoot disabled\n", "SecureBoot disabled\nPlatform is in Setup Mode\n"])
def test_unattended_secureboot_off_not_queued(uefi, sb):
    """Entscheidung Thorsten 2026-12-19: unbeaufsichtigt bei Secure Boot aus kein MOK, nur Hinweis."""
    run = FakeRun(sb=sb)
    state, text = secureboot.unattended(run=run, **uefi)
    assert state == secureboot.OFF and not _imported(run)
    assert text == "Secure Boot aus – MOK nicht eingeschrieben; später mit sudo bashclub-mok-enroll"


def test_unattended_secureboot_on_queued(uefi):
    run = FakeRun()
    assert secureboot.unattended(run=run, **uefi)[0] == secureboot.QUEUED and _imported(run)
    state, text = secureboot.unattended(run=FakeRun(imported=1), **uefi)
    assert state == secureboot.FAILED and "Vormerken fehlgeschlagen" in text


def test_unattended_nothing_to_do(uefi, tmp_path, monkeypatch):
    run = FakeRun(enrolled="is already enrolled\n")
    assert secureboot.unattended(run=run, **uefi) == (None, None) and not _imported(run)
    assert secureboot.unattended(run=FakeRun(), **{**uefi, "efi": tmp_path / "keine-efi"}) == (None, None)
    monkeypatch.setattr(secureboot, "skipped", True)                # im Assistenten abgelehnt
    assert secureboot.unattended(run=FakeRun(), **uefi) == (None, None)


def test_tui_reboots_after_mok_import(disks, tmp_path):
    args = cli.parser().parse_args(["tui", "--packages", "p"])
    assert cli.tui(args, lambda: disks, ScriptedUI([]), language="de",
                   sb_check=lambda ui: secureboot.REBOOT) == cli.REBOOT


def test_whiptail_focus_on_button(monkeypatch):
    # Kurze Meldungen und Fragen ohne --scrolltext: sonst liegt der Fokus im
    # Text statt auf OK/Ja (gefunden 2026-10-24), nur lange Texte scrollen
    calls = []
    monkeypatch.setattr(wizard.subprocess, "run",
                        lambda argv, **kw: calls.append(argv) or subprocess.CompletedProcess(argv, 0, "", ""))
    ui = wizard.WhiptailUI()
    ui.message("Installation abgeschlossen.\n\nMit OK wird neu gestartet.")
    ui.yesno("Jetzt installieren?")
    ui.message("\n".join(f"Zeile {i}" for i in range(30)))
    assert "--scrolltext" not in calls[0] and "--scrolltext" not in calls[1]
    assert "--scrolltext" in calls[2]
    assert calls[0][calls[0].index("--msgbox") + 2] == "10"            # Höhe nach Inhalt


def test_mok_import_from_boot_menu(uefi):
    run = FakeRun()
    ui = ScriptedUI([])
    assert secureboot.import_key(ui, run=run, **uefi) == secureboot.REBOOT
    assert run.calls[-1][0] == ["mokutil", "--import", str(uefi["cert"])] and "Enroll MOK" in ui.messages[-1]
    assert secureboot.import_key(ui, run=FakeRun(enrolled="is already enrolled\n"), **uefi) == secureboot.READY
    # Auch bei ausgeschaltetem Secure Boot vormerken (für später)
    assert secureboot.import_key(ui, run=FakeRun(sb="SecureBoot disabled\n"), **uefi) == secureboot.REBOOT
    assert secureboot.import_key(ui, run=FakeRun(imported=1), **uefi) == secureboot.SHELL


def test_updates_choices(disks):
    # Keine automatischen Updates: keine Uhrzeiten; asap: keine Uhrzeit (Updates
    # stündlich); window: ungültige Uhrzeit für den Neustart wird erneut gefragt
    ui = ScriptedUI([*REGION, None, None, PW, PW, "off", ids("nvme-A"), False])
    assert wizard.run(ui, disks)["updates"] == {"auto": False, "reboot": "never"}
    ui = ScriptedUI([*REGION, None, None, PW, PW, "asap", ids("nvme-A"), False])
    cfg = wizard.run(ui, disks)
    assert cfg["updates"] == {"auto": True, "reboot": "asap", "time": "hourly"}
    ok, text = wizard.summary(cfg, disks)
    assert ok and "Updates: stündlich, Neustart bei Bedarf sofort" in text
    ui = ScriptedUI([*REGION, None, None, PW, PW, "window", "25:00", "03:15", ids("nvme-A"), False])
    cfg = wizard.run(ui, disks)
    assert cfg["updates"] == {"auto": True, "reboot": "window", "time": "hourly", "reboot_time": "03:15"}
    assert any("Ungültige Uhrzeit" in m for m in ui.messages)
    cfg["updates"]["time"] = "02:00"                                  # aus der Antwortdatei
    assert "Updates: täglich um 02:00, Neustart bei Bedarf um 03:15" in wizard.summary(cfg, disks)[1]


def test_kernel_line_asked_when_iso_has_both(disks):
    """Normal gestartet, ISO mit beiden Linien: Frage nach den Updates,
    Vorgabe stable (bashclub-os#42)."""
    ui = ScriptedUI([*REGION, *ACCESS, None, ids("nvme-A"), False])
    cfg = wizard.run(ui, disks, kernel_lines=("stable", "current"))
    assert cfg["kernel_line"] == "stable"
    assert ui.choices[6] == ["stable", "current"] and ui.defaults[6] == "stable"
    assert any(t.startswith("Kernel-Linie: stable für bewährte Hardware") for t in ui.texts)
    ui = ScriptedUI([*REGION, *ACCESS, "current", ids("nvme-A"), False])
    cfg = wizard.run(ui, disks, kernel_lines=("stable", "current"))
    assert cfg["kernel_line"] == "current"
    ok, text = wizard.summary(cfg, disks)
    assert ok and "Kernel-Linie: aktuell (Kernel und Firmware aus backports)" in text


def test_kernel_line_from_boot_menu_without_question(disks):
    # Über „neue Hardware“ gestartet: keine Frage, Linie aktuell
    ui = ScriptedUI([*REGION, *ACCESS, ids("nvme-A"), False])
    cfg = wizard.run(ui, disks, kernel_lines=("stable", "current"), boot_line="current")
    assert cfg["kernel_line"] == "current" and ["stable", "current"] not in ui.choices
    # ISO nur mit stable: keine Frage, nichts in der Antwortdatei
    ui = ScriptedUI([*REGION, *ACCESS, ids("nvme-A"), False])
    cfg = wizard.run(ui, disks, boot_line="current")
    assert "kernel_line" not in cfg
