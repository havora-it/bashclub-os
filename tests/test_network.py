"""Netzwerk im Live-System: sysfs und ip-Ausgaben als Attrappe."""

import json
import subprocess

import pytest

from bashclub_install import network


class FakeRun:
    def __init__(self, fail=()):
        self.calls, self.fail = [], set(fail)

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        out = "[]"
        if argv[:4] == ["ip", "-j", "-4", "addr"] and argv[-1] == "eno1":
            out = json.dumps([{"addr_info": [{"local": "192.168.1.23", "prefixlen": 24}]}])
        if argv[:4] == ["ip", "-j", "-4", "route"] and argv[-1] == "eno1":
            out = json.dumps([{"dst": "default", "gateway": "192.168.1.1"}])
        return subprocess.CompletedProcess(argv, 1 if argv[0] in self.fail else 0, out, "")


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
    (root / "wlp2s0" / "device").mkdir(parents=True)     # WLAN: nicht angeboten
    (root / "wlp2s0" / "wireless").mkdir()
    return root


def test_interfaces(sysfs, tmp_path):
    live = network.Live(sysfs, tmp_path / "resolv.conf", FakeRun())
    nics = live.interfaces()
    assert [n.name for n in nics] == ["eno1", "eno2"]
    assert nics[0] == network.Interface("eno1", "aa:00:00:00:00:01", "igb", True, ["192.168.1.23/24"], "192.168.1.1")
    assert nics[1].carrier is False and nics[1].addresses == [] and nics[1].driver == "r8169"


def test_dns(tmp_path):
    resolv = tmp_path / "resolv.conf"
    resolv.write_text("# dhcpcd\nsearch lan\nnameserver 192.168.1.1\nnameserver fd00::1\n")
    assert network.Live(tmp_path, resolv, FakeRun()).dns() == ["192.168.1.1", "fd00::1"]
    assert network.Live(tmp_path, tmp_path / "fehlt", FakeRun()).dns() == []


def test_apply_static(tmp_path):
    run = FakeRun()
    resolv = tmp_path / "resolv.conf"
    network.Live(tmp_path, resolv, run, sleep=lambda s: None).apply_static(
        "eno1", "10.1.0.5/24", "10.1.0.1", ["9.9.9.9", "1.1.1.1"])
    assert run.calls[0] == ["systemctl", "stop", "dhcpcd.service"]
    # pkill findet so lange etwas, bis kein dhcpcd mehr läuft (hier: sofort Rückgabe 0 → bis zu 10 Versuche)
    assert run.calls.count(["pkill", "-x", "dhcpcd"]) == 10
    assert ["ip", "addr", "add", "10.1.0.5/24", "dev", "eno1"] in run.calls
    assert run.calls[-1] == ["ip", "route", "replace", "default", "via", "10.1.0.1", "dev", "eno1"]
    assert resolv.read_text() == "nameserver 9.9.9.9\nnameserver 1.1.1.1\n"
    run = FakeRun(fail={"pkill"})
    network.Live(tmp_path, resolv, run, sleep=lambda s: None).apply_static("eno1", "10.1.0.5/24", "", ["9.9.9.9"])
    assert run.calls.count(["pkill", "-x", "dhcpcd"]) == 1 and not any(c[:2] == ["ip", "route"] for c in run.calls)


def test_apply_dhcp_waits_for_lease(tmp_path):
    run = FakeRun()
    network.Live(tmp_path, tmp_path / "r", run, sleep=lambda s: None).apply_dhcp("eno1")
    assert ["systemctl", "start", "dhcpcd.service"] in run.calls
    assert run.calls[-1][:4] == ["ip", "-j", "-4", "addr"]          # Lease sofort da: keine weitere Runde


def test_probe(tmp_path):
    assert network.Live(tmp_path, tmp_path / "r", FakeRun()).probe("10.0.0.1") == []
    problems = network.Live(tmp_path, tmp_path / "r", FakeRun(fail={"ping", "curl"})).probe("10.0.0.1")
    assert len(problems) == 2 and "10.0.0.1" in problems[0] and "deb.debian.org" in problems[1]
    assert network.Live(tmp_path, tmp_path / "r", FakeRun(fail={"ping"})).probe("") == []


@pytest.mark.parametrize("text,expected", [("192.168.1.5/24", "192.168.1.5/24"), (" 10.0.0.2/8 ", "10.0.0.2/8"),
                                           ("2001:db8::5/64", "2001:db8::5/64")])
def test_parse_address(text, expected):
    assert network.parse_address(text) == expected


@pytest.mark.parametrize("text", ["192.168.1.5", "192.168.1.5/32", "192.168.1.300/24", "foo/24", ""])
def test_parse_address_invalid(text):
    with pytest.raises(ValueError):
        network.parse_address(text)
