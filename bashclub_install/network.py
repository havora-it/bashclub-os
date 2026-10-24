"""Netzwerk im Live-System: Karten finden, DHCP-Werte lesen, feste Adresse
sofort setzen und prüfen, ob Gateway und Paketquelle erreichbar sind.

Im Live-System bezieht dhcpcd auf allen Karten eine Adresse. Der Assistent
zeigt sie an; wer anpasst, bekommt die Werte sofort im Live-System (für
debootstrap und apt), das installierte System dieselben per systemd-networkd.
"""

import ipaddress
import json
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

from bashclub_install.i18n import _

PROBE_URL = "http://deb.debian.org/debian/"
DEFAULT_DNS = ["9.9.9.9", "149.112.112.112"]


@dataclass
class Interface:
    name: str
    mac: str
    driver: str
    carrier: bool
    addresses: list = field(default_factory=list)
    gateway: str = ""


def parse_address(text):
    """„192.168.10.5/24“ → normalisiert; ValueError ohne Präfix oder ungültig."""
    text = text.strip()
    if "/" not in text:
        raise ValueError(_("Präfix fehlt (z. B. /24)"))
    iface = ipaddress.ip_interface(text)
    if iface.network.prefixlen == iface.max_prefixlen:
        raise ValueError(_("Präfix fehlt (z. B. /24)"))
    return str(iface)


def parse_ip(text):
    return str(ipaddress.ip_address(text.strip()))


class Live:
    """Zugriff auf das laufende System; in Tests ersetzt."""

    def __init__(self, sysfs=Path("/sys/class/net"), resolv=Path("/etc/resolv.conf"), run=subprocess.run,
                 sleep=time.sleep):
        self.sysfs, self.resolv, self.run, self.sleep = sysfs, resolv, run, sleep

    def _json(self, argv):
        result = self.run(argv, capture_output=True, text=True)
        try:
            return json.loads(result.stdout or "[]")
        except ValueError:
            return []

    def interfaces(self):
        """Physische Ethernet-Karten (mit device, ohne WLAN), nach Name."""
        found = []
        for path in sorted(self.sysfs.iterdir()) if self.sysfs.is_dir() else []:
            if not (path / "device").exists() or (path / "wireless").exists():
                continue
            try:
                carrier = (path / "carrier").read_text().strip() == "1"
            except OSError:                     # Karte down: carrier nicht lesbar
                carrier = False
            driver = path / "device" / "driver"
            name = path.name
            routes = self._json(["ip", "-j", "-4", "route", "show", "default", "dev", name])
            found.append(Interface(
                name=name, mac=(path / "address").read_text().strip(),
                driver=driver.resolve().name if driver.exists() else "?", carrier=carrier,
                addresses=self._addresses(name),
                gateway=next((r["gateway"] for r in routes if "gateway" in r), "")))
        return found

    def dns(self):
        if not self.resolv.is_file():
            return []
        return [line.split()[1] for line in self.resolv.read_text().splitlines()
                if line.startswith("nameserver ") and len(line.split()) > 1]

    def _addresses(self, name, family="-4"):
        return [f"{a['local']}/{a['prefixlen']}" for entry in self._json(["ip", "-j", family, "addr", "show", "dev", name])
                for a in entry.get("addr_info", [])]

    def apply_static(self, name, address, gateway, dns):
        """dhcpcd ganz anhalten, dann Adresse, Route und DNS von Hand. Solange
        irgendein dhcpcd läuft, kann er die Lease zurückholen (getestet
        2026-10-24). Andere Karten verlieren dabei ihre Lease; für die
        Installation zählt nur die gewählte."""
        self.run(["systemctl", "stop", "dhcpcd.service"], capture_output=True)
        # Auch dhcpcd-Instanzen außerhalb des Dienstes; erst weiter, wenn keiner mehr läuft
        for _attempt in range(10):
            if self.run(["pkill", "-x", "dhcpcd"], capture_output=True).returncode != 0:
                break
            self.sleep(1)
        self.run(["ip", "addr", "flush", "dev", name], capture_output=True)
        self.run(["ip", "link", "set", name, "up"], capture_output=True)
        self.run(["ip", "addr", "add", address, "dev", name], capture_output=True)
        if gateway:
            self.run(["ip", "route", "replace", "default", "via", gateway, "dev", name], capture_output=True)
        self.resolv.write_text("".join(f"nameserver {d}\n" for d in dns))

    def apply_dhcp(self, name):
        """Zurück zu DHCP (nach einem Versuch mit fester Adresse); wartet auf die Lease."""
        self.run(["ip", "addr", "flush", "dev", name], capture_output=True)
        self.run(["systemctl", "start", "dhcpcd.service"], capture_output=True)
        for _attempt in range(20):
            if self._addresses(name):
                return
            self.sleep(1)

    def probe(self, gateway):
        """Leere Liste, wenn alles erreichbar ist; sonst die Probleme als Text."""
        problems = []
        if gateway and self.run(["ping", "-c", "1", "-W", "2", gateway], capture_output=True).returncode != 0:
            problems.append(_("Gateway {gateway} antwortet nicht auf ping.").format(gateway=gateway))
        if self.run(["curl", "-fsS", "-o", "/dev/null", "-m", "10", PROBE_URL], capture_output=True).returncode != 0:
            problems.append(_("{url} ist nicht erreichbar (DNS oder Internet).").format(url=PROBE_URL))
        return problems
