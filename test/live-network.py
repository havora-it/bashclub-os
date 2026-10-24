"""Netzwerk im Live-System der ISO prüfen (läuft dort als root, PYTHONPATH
/usr/share/bashclub-install): DHCP-Werte lesen, feste Adresse setzen und
prüfen, zurück zu DHCP. Aufruf: live-network.py <feste-adresse/präfix> <gateway>"""
import subprocess
import sys
import time

from bashclub_install import network

static, gateway = sys.argv[1], sys.argv[2]
live = network.Live()


def addresses(name):
    return next(n for n in live.interfaces() if n.name == name).addresses


def step(text, ok):
    print(("OK    " if ok else "FEHLT ") + text, flush=True)
    if not ok:
        print("NETZ-FEHLER")
        sys.exit(1)


nics = live.interfaces()
print(nics, live.dns())
step("eine Karte mit DHCP-Adresse und Gateway", len(nics) == 1 and nics[0].addresses and nics[0].gateway == gateway)
nic = nics[0]
step("Gateway und deb.debian.org per DHCP erreichbar", live.probe(nic.gateway) == [])
live.apply_static(nic.name, static, gateway, ["1.1.1.1", "9.9.9.9"])
step("feste Adresse gesetzt, DHCP-Adresse weg", addresses(nic.name) == [static])
step("DNS aus der Eingabe", live.dns() == ["1.1.1.1", "9.9.9.9"])
step("mit fester Adresse erreichbar", live.probe(gateway) == [])
time.sleep(40)
step("dhcpcd holt sich die Karte nicht zurück", addresses(nic.name) == [static] and live.dns()[0] == "1.1.1.1")
live.apply_dhcp(nic.name)
for _ in range(30):
    found = addresses(nic.name)
    if found and found != [static]:
        break
    time.sleep(1)
step(f"wieder DHCP: {found}", found and static not in found)
step("mit DHCP erreichbar", live.probe(gateway) == [])
print(subprocess.run(["cat", "/etc/resolv.conf"], capture_output=True, text=True).stdout)
print("NETZ-OK")
