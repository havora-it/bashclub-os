"""Netzwerk mit NetworkManager: im Live-System Karten finden, DHCP-Werte
lesen, Ethernet oder WLAN verbinden (DHCP oder fest), die übrigen Karten
abschalten und die Routen prüfen; für das installierte System die
Verbindung als Keyfile.

Im Live-System verwaltet nur NetworkManager die Karten (kein dhcpcd, kein
ifupdown): Zwei DHCP-Clients nebeneinander überschrieben eine feste Adresse
aus dem Assistenten (gefunden 2026-10-24).
"""

import hashlib
import ipaddress
import json
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from bashclub_install import clock
from bashclub_install.i18n import _

PROBE_URL = "https://deb.debian.org/debian/"
DEFAULT_DNS = ["9.9.9.9", "149.112.112.112"]
ETHERNET, WIFI = "ethernet", "wifi"
CONNECTION = "bashclub"


@dataclass
class Interface:
    name: str
    mac: str
    driver: str
    carrier: bool
    addresses: list = field(default_factory=list)
    gateway: str = ""
    kind: str = ETHERNET


@dataclass
class Network:
    """Ein WLAN aus der Suche."""
    ssid: str
    signal: int
    security: str

    @property
    def secured(self):
        return self.security.strip() not in ("", "--")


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


def wpa_psk(ssid, passphrase):
    """WPA2-Personal: PSK aus Passwort und SSID (wie wpa_passphrase), damit
    das Passwort selbst nirgends gespeichert wird."""
    if not 8 <= len(passphrase) <= 63:
        raise ValueError(_("Das WLAN-Passwort hat 8 bis 63 Zeichen."))
    return hashlib.pbkdf2_hmac("sha1", passphrase.encode(), ssid.encode(), 4096, 32).hex()


def split_terse(line):
    """nmcli -t trennt mit „:“ und schreibt „\\:“ für Doppelpunkte im Wert."""
    return [part.replace("\\:", ":").replace("\\\\", "\\") for part in re.split(r"(?<!\\):", line)]


def ip_settings(net, family):
    """(Methode, Adresse, Gateway, DNS) für IPv4 bzw. IPv6: die Familie der
    festen Adresse manuell, die andere automatisch."""
    if net["dhcp"] or (":" in net["address"]) != (family == 6):
        return "auto", "", "", []
    return "manual", net["address"], net.get("gateway", ""), net.get("dns", [])


def keyfile(net):
    """NetworkManager-Keyfile für das installierte System; None, wenn die
    Standardverbindungen von NetworkManager genügen (DHCP auf jeder Karte)."""
    wifi = net.get("wifi")
    if not wifi and net["dhcp"] and not net.get("mac"):
        return None
    kind = WIFI if wifi else ETHERNET
    mac = [f"mac-address={net['mac']}"] if net.get("mac") else []
    lines = ["[connection]", f"id={CONNECTION}", f"type={kind}", "autoconnect=true", ""]
    if kind == ETHERNET:
        lines += ["[ethernet]", *mac, ""]
    else:
        lines += ["[wifi]", "mode=infrastructure", f"ssid={wifi['ssid']}", *mac, ""]
        if wifi.get("psk"):
            lines += ["[wifi-security]", "key-mgmt=wpa-psk", f"psk={wifi['psk']}", ""]
    for family in (4, 6):
        method, address, gateway, dns = ip_settings(net, family)
        lines += [f"[ipv{family}]", f"method={method}"]
        if method == "manual":
            lines.append(f"address1={address}" + (f",{gateway}" if gateway else ""))
            if dns:
                lines.append("dns=" + "".join(f"{d};" for d in dns))
        lines.append("")
    return "\n".join(lines)


class Live:
    """Zugriff auf das laufende System; in Tests ersetzt."""

    def __init__(self, sysfs=Path("/sys/class/net"), run=subprocess.run):
        self.sysfs, self.run = sysfs, run

    def _out(self, argv):
        return self.run(argv, capture_output=True, text=True)

    def _json(self, argv):
        try:
            return json.loads(self._out(argv).stdout or "[]")
        except ValueError:
            return []

    def interfaces(self):
        """Physische Karten (mit device), Ethernet und WLAN, nach Name."""
        found = []
        for path in sorted(self.sysfs.iterdir()) if self.sysfs.is_dir() else []:
            if not (path / "device").exists():
                continue
            try:
                carrier = (path / "carrier").read_text().strip() == "1"
            except OSError:                     # Karte down: carrier nicht lesbar
                carrier = False
            driver = path / "device" / "driver"
            name = path.name
            addrs = self._json(["ip", "-j", "-4", "addr", "show", "dev", name])
            routes = self._json(["ip", "-j", "-4", "route", "show", "default", "dev", name])
            wifi = (path / "wireless").exists() or (path / "phy80211").exists()
            found.append(Interface(
                name=name, mac=(path / "address").read_text().strip(),
                driver=driver.resolve().name if driver.exists() else "?", carrier=carrier,
                addresses=[f"{a['local']}/{a['prefixlen']}" for entry in addrs for a in entry.get("addr_info", [])],
                gateway=next((r["gateway"] for r in routes if "gateway" in r), ""),
                kind=WIFI if wifi else ETHERNET))
        return found

    def dns(self, name):
        result = self._out(["nmcli", "-g", "IP4.DNS", "device", "show", name])
        return [d for d in result.stdout.replace("|", " ").split() if d]

    def domain(self):
        """Erste Domain aus DHCP (Optionen 15/119) der verbundenen Karten, sonst ''."""
        try:
            result = self._out(["nmcli", "-g", "IP4.DOMAIN", "device", "show"])
        except OSError:
            return ""
        return next((d.lower().rstrip(".") for d in result.stdout.replace("|", " ").split() if d.rstrip(".")), "")

    def scan(self, name):
        """WLANs in Reichweite, je SSID das stärkste Signal, stärkste zuerst."""
        self._out(["nmcli", "radio", "wifi", "on"])
        result = self._out(["nmcli", "-t", "-f", "SSID,SIGNAL,SECURITY", "device", "wifi", "list",
                            "ifname", name, "--rescan", "yes"])
        best = {}
        for line in result.stdout.splitlines():
            ssid, signal, security = (split_terse(line) + ["", "", ""])[:3]
            signal = int(signal) if signal.isdigit() else 0
            if ssid and (ssid not in best or signal > best[ssid].signal):
                best[ssid] = Network(ssid, signal, security)
        return sorted(best.values(), key=lambda n: (-n.signal, n.ssid))

    def connect(self, nic, net):
        """Verbindung „bashclub“ auf dieser Karte aktivieren, alle anderen Karten
        trennen, fremde Default-Routen entfernen. Fehlermeldung oder ""."""
        for other in self.interfaces():
            if other.name != nic.name:
                self._out(["nmcli", "device", "set", other.name, "autoconnect", "no"])
                self._out(["nmcli", "device", "disconnect", other.name])
        self._out(["nmcli", "connection", "delete", CONNECTION])
        argv = ["nmcli", "connection", "add", "type", nic.kind, "ifname", nic.name, "con-name", CONNECTION,
                "connection.autoconnect", "yes"]
        if nic.kind == WIFI:
            argv += ["ssid", net["wifi"]["ssid"]]
            if net["wifi"].get("psk"):
                argv += ["wifi-sec.key-mgmt", "wpa-psk", "wifi-sec.psk", net["wifi"]["psk"]]
        for family in (4, 6):
            method, address, gateway, dns = ip_settings(net, family)
            argv += [f"ipv{family}.method", method]
            if method == "manual":
                argv += [f"ipv{family}.addresses", address]
                if gateway:
                    argv += [f"ipv{family}.gateway", gateway]
                if dns:
                    argv += [f"ipv{family}.dns", ",".join(dns)]
        for step in (argv, ["nmcli", "--wait", "45", "connection", "up", CONNECTION]):
            result = self._out(step)
            if result.returncode != 0:
                detail = (result.stderr or result.stdout).strip() or f"{step[1:4]}: {result.returncode}"
                if nic.kind == WIFI and re.search(r"psk|secrets|password", detail, re.IGNORECASE):
                    return _("WLAN-Passwort falsch?") + f"\n({detail})"
                return detail
        self.fix_routes(nic.name)
        return ""

    def fix_routes(self, name):
        """Nur die gewählte Karte behält ein Default-Gateway."""
        for route in self._json(["ip", "-j", "-4", "route", "show", "default"]):
            if route.get("dev") != name:
                via = ["via", route["gateway"]] if "gateway" in route else []
                self._out(["ip", "route", "del", "default", *via, "dev", route["dev"]])

    def refresh(self, nic):
        """Aktueller Stand einer Karte (Adressen, Gateway nach dem Verbinden)."""
        return next((n for n in self.interfaces() if n.name == nic.name), nic)

    def probe(self, gateway):
        """Leere Liste, wenn alles erreichbar ist; sonst die Probleme als Text."""
        problems = []
        if gateway and self._out(["ping", "-c", "1", "-W", "2", gateway]).returncode != 0:
            problems.append(_("Gateway {gateway} antwortet nicht auf ping.").format(gateway=gateway))
        if self._out(["curl", "-fsS", "-o", "/dev/null", "-m", "10", PROBE_URL]).returncode != 0:
            problems.append(_("{url} ist nicht erreichbar (DNS oder Internet).").format(url=PROBE_URL))
        elif not clock.sync(run=self.run, seconds=30):
            # Netz da, aber keine NTP-Zeit: falsche Uhr lässt die Signaturprüfung scheitern
            problems.append(clock.warning())
        return problems
