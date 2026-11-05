"""Netzwerk im Live-System: sysfs und ip-Ausgaben als Attrappe."""

import json
import subprocess

import pytest

from bashclub_install import network


class FakeRun:
    """subprocess.run-Attrappe: ip-Ausgaben für eno1, nmcli-Antworten vorgegeben."""

    def __init__(self, fail=(), scan="", routes=None):
        self.calls, self.fail, self.scan, self.routes = [], set(fail), scan, routes

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        out = "[]"
        if argv[:4] == ["ip", "-j", "-4", "addr"] and argv[-1] == "eno1":
            out = json.dumps([{"addr_info": [{"local": "192.168.1.23", "prefixlen": 24}]}])
        if argv[:5] == ["ip", "-j", "-4", "route", "show"]:
            if argv[-1] == "eno1":
                out = json.dumps([{"dst": "default", "gateway": "192.168.1.1"}])
            elif argv[-1] == "default" and self.routes is not None:
                out = json.dumps(self.routes)
        if argv[:3] == ["nmcli", "-g", "IP4.DNS"]:
            out = "192.168.1.1 | 9.9.9.9\n"
        if argv[:2] == ["nmcli", "-t"]:
            out = self.scan
        fails = argv[0] in self.fail or " ".join(argv[:3]) in self.fail
        return subprocess.CompletedProcess(argv, 1 if fails else 0, out, "Fehler" if fails else "")


@pytest.fixture
def sysfs(tmp_path):
    root = tmp_path / "net"
    drivers = tmp_path / "drivers"
    for name, mac, driver, carrier in (("eno1", "aa:00:00:00:00:01", "igb", "1"),
                                       ("eno2", "aa:00:00:00:00:02", "r8169", None)):
        d = root / name
        (d / "device").mkdir(parents=True)
        (drivers / driver).mkdir(parents=True)
        (d / "device" / "driver").symlink_to(drivers / driver)
        (d / "address").write_text(mac + "\n")
        if carrier:
            (d / "carrier").write_text(carrier + "\n")
    (root / "lo").mkdir()                                # virtuell: kein device
    (root / "wlp2s0" / "device").mkdir(parents=True)     # WLAN
    (root / "wlp2s0" / "wireless").mkdir()
    (root / "wlp2s0" / "address").write_text("aa:00:00:00:00:03\n")
    return root


def test_interfaces(sysfs, tmp_path):
    nics = network.Live(sysfs, FakeRun()).interfaces()
    assert [n.name for n in nics] == ["eno1", "eno2", "wlp2s0"]
    assert nics[0] == network.Interface("eno1", "aa:00:00:00:00:01", "igb", True, ["192.168.1.23/24"], "192.168.1.1")
    assert nics[1].carrier is False and nics[1].addresses == [] and nics[1].driver == "r8169"
    assert nics[2].kind == network.WIFI and nics[0].kind == network.ETHERNET


def test_dns():
    assert network.Live(run=FakeRun()).dns("eno1") == ["192.168.1.1", "9.9.9.9"]


def test_scan_best_signal_per_ssid():
    scan = "Heim:70:WPA2\nHeim:40:WPA2\nGast:55:\nmit\\:Doppelpunkt:30:WPA1 WPA2\n:20:WPA2\n"
    found = network.Live(run=FakeRun(scan=scan)).scan("wlp2s0")
    assert [(n.ssid, n.signal, n.secured) for n in found] == [
        ("Heim", 70, True), ("Gast", 55, False), ("mit:Doppelpunkt", 30, True)]


def test_connect_ethernet_static_disconnects_others(sysfs):
    routes = [{"dst": "default", "gateway": "192.168.1.1", "dev": "eno1"},
              {"dst": "default", "gateway": "10.0.0.1", "dev": "eno2"}]
    run = FakeRun(routes=routes)
    live = network.Live(sysfs, run)
    nic = live.interfaces()[0]
    net = {"dhcp": False, "mac": nic.mac, "address": "10.1.0.5/24", "gateway": "10.1.0.1", "dns": ["9.9.9.9", "1.1.1.1"]}
    assert live.connect(nic, net) == ""
    assert ["nmcli", "device", "disconnect", "eno2"] in run.calls and ["nmcli", "device", "disconnect", "wlp2s0"] in run.calls
    assert ["nmcli", "device", "disconnect", "eno1"] not in run.calls
    add = next(c for c in run.calls if c[:3] == ["nmcli", "connection", "add"])
    assert add[add.index("ipv4.method") + 1] == "manual" and add[add.index("ipv4.addresses") + 1] == "10.1.0.5/24"
    assert add[add.index("ipv4.dns") + 1] == "9.9.9.9,1.1.1.1" and add[add.index("ipv6.method") + 1] == "auto"
    assert ["nmcli", "--wait", "45", "connection", "up", "bashclub"] in run.calls
    # Fremde Default-Route entfernt, die eigene bleibt
    assert ["ip", "route", "del", "default", "via", "10.0.0.1", "dev", "eno2"] in run.calls
    assert not any(c[:3] == ["ip", "route", "del"] and "eno1" in c for c in run.calls)


def test_connect_wifi_and_error(sysfs):
    run = FakeRun()
    live = network.Live(sysfs, run)
    wlan = live.interfaces()[2]
    psk = network.wpa_psk("Heim", "geheimwlan")
    assert live.connect(wlan, {"dhcp": True, "mac": wlan.mac, "wifi": {"ssid": "Heim", "psk": psk}}) == ""
    add = next(c for c in run.calls if c[:3] == ["nmcli", "connection", "add"])
    assert add[add.index("type") + 1] == "wifi" and add[add.index("ssid") + 1] == "Heim"
    assert add[add.index("wifi-sec.psk") + 1] == psk
    run = FakeRun(fail={"nmcli --wait 45"})
    assert network.Live(sysfs, run).connect(wlan, {"dhcp": True, "wifi": {"ssid": "Heim"}}) == "Fehler"
    # Rohtext von nmcli bei falschem Passwort → verständlicher Hinweis (gesehen 2026-10-24)
    class PskRun(FakeRun):
        def __call__(self, argv, **kw):
            result = super().__call__(argv, **kw)
            if argv[:3] == ["nmcli", "--wait", "45"]:
                result.returncode, result.stderr = 4, "Warning: password for '802-11-wireless-security.psk' not given"
            return result
    assert network.Live(sysfs, PskRun()).connect(wlan, {"dhcp": True, "wifi": {"ssid": "Heim"}}).startswith(
        "WLAN-Passwort falsch?")


def test_probe(monkeypatch):
    from bashclub_install import clock
    monkeypatch.setattr(clock, "sync", lambda **kw: True)
    assert network.Live(run=FakeRun()).probe("10.0.0.1") == []
    # Netz da, Uhr nicht per NTP gestellt: Warnung mit der aktuellen Uhrzeit
    monkeypatch.setattr(clock, "sync", lambda **kw: False)
    problems = network.Live(run=FakeRun()).probe("10.0.0.1")
    assert len(problems) == 1 and "nicht per NTP" in problems[0]
    monkeypatch.setattr(clock, "sync", lambda **kw: True)
    problems = network.Live(run=FakeRun(fail={"ping", "curl"})).probe("10.0.0.1")
    assert len(problems) == 2 and "10.0.0.1" in problems[0] and "deb.debian.org" in problems[1]
    assert network.Live(run=FakeRun(fail={"ping"})).probe("") == []


@pytest.mark.parametrize("text,expected", [("192.168.1.5/24", "192.168.1.5/24"), (" 10.0.0.2/8 ", "10.0.0.2/8"),
                                           ("2001:db8::5/64", "2001:db8::5/64")])
def test_parse_address(text, expected):
    assert network.parse_address(text) == expected


@pytest.mark.parametrize("text", ["192.168.1.5", "192.168.1.5/32", "192.168.1.300/24", "foo/24", ""])
def test_parse_address_invalid(text):
    with pytest.raises(ValueError):
        network.parse_address(text)


def test_live_domain_from_nmcli():
    class Done:
        stdout = "fritz.box\n\n\n"

    assert network.Live(run=lambda argv, **kw: Done()).domain() == "fritz.box"

    def missing(argv, **kw):
        raise FileNotFoundError("nmcli")
    assert network.Live(run=missing).domain() == ""
