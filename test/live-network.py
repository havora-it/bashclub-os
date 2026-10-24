"""Netzwerk im Live-System der ISO prüfen (läuft dort als root, PYTHONPATH
/usr/share/bashclub-install), mit NetworkManager wie im Assistenten:
Ethernet per DHCP, fest, zurück zu DHCP; WLAN gegen einen simulierten Access
Point (mac80211_hwsim + hostapd, WPA2): Suche, falsches und richtiges
Passwort. Aufruf: live-network.py <feste-adresse/präfix> <gateway> [apt-proxy]"""
import os
import subprocess
import sys
import time

from bashclub_install import network

static, gateway = sys.argv[1], sys.argv[2]
proxy = sys.argv[3] if len(sys.argv) > 3 else ""
live = network.Live()


def nic(name):
    return next(n for n in live.interfaces() if n.name == name)


def step(text, ok):
    print(("OK    " if ok else "FEHLT ") + text, flush=True)
    if not ok:
        print("NETZ-FEHLER")
        sys.exit(1)


def sh(*argv, **kw):
    return subprocess.run(argv, capture_output=True, text=True, **kw)


# hostapd für den simulierten Access Point, solange Ethernet steht
env = {**os.environ, "DEBIAN_FRONTEND": "noninteractive", **({"http_proxy": proxy} if proxy else {})}
step("hostapd installiert", sh("apt-get", "install", "-y", "-q", "hostapd", env=env).returncode == 0)

eth = next(n for n in live.interfaces() if n.kind == network.ETHERNET)
print(eth, live.dns(eth.name))
step("Ethernet mit DHCP-Adresse und Gateway (NetworkManager)", eth.addresses and eth.gateway == gateway)
step("Gateway und deb.debian.org per DHCP erreichbar", live.probe(eth.gateway) == [])
fixed = {"dhcp": False, "mac": eth.mac, "address": static, "gateway": gateway, "dns": ["1.1.1.1", "9.9.9.9"]}
step("feste Adresse aktiviert", live.connect(eth, fixed) == "")
step("nur die feste Adresse", nic(eth.name).addresses == [static])
step("DNS aus der Eingabe", live.dns(eth.name) == ["1.1.1.1", "9.9.9.9"])
step("mit fester Adresse erreichbar", live.probe(gateway) == [])
time.sleep(40)
step("nach 40 s unverändert", nic(eth.name).addresses == [static])
step("zurück zu DHCP", live.connect(eth, {"dhcp": True, "mac": eth.mac}) == "")
found = nic(eth.name).addresses
step(f"wieder DHCP: {found}", found and static not in found)
step("mit DHCP erreichbar", live.probe(gateway) == [])

# WLAN: zwei simulierte Funkkarten, die zweite wird Access Point
sh("modprobe", "mac80211_hwsim", "radios=2")
time.sleep(5)
wlans = [n for n in live.interfaces() if n.kind == network.WIFI]
step(f"zwei WLAN-Karten: {[w.name for w in wlans]}", len(wlans) == 2)
client, ap = wlans
sh("nmcli", "device", "set", ap.name, "managed", "no")
sh("ip", "addr", "add", "10.99.0.1/24", "dev", ap.name)
with open("/run/hostapd-test.conf", "w") as f:
    f.write(f"interface={ap.name}\ndriver=nl80211\nssid=bashclub-test\nhw_mode=g\nchannel=6\n"
            "wpa=2\nwpa_key_mgmt=WPA-PSK\nrsn_pairwise=CCMP\nwpa_passphrase=geheimwlan\n")
# NetworkManager gibt die Karte verzögert frei; startet hostapd zu früh, bleibt
# sie im Modus managed (gesehen 2026-10-24). Deshalb warten und prüfen.
ap_mode = False
for _ in range(3):
    time.sleep(3)
    sh("pkill", "-x", "hostapd")
    sh("hostapd", "-B", "-f", "/run/hostapd.log", "/run/hostapd-test.conf")
    time.sleep(4)
    if "type AP" in sh("iw", "dev", ap.name, "info").stdout:
        ap_mode = True
        break
step("Access Point läuft (Modus AP)", ap_mode)
networks = []
for _ in range(5):
    networks = live.scan(client.name)
    if any(n.ssid == "bashclub-test" for n in networks):
        break
    time.sleep(3)
print(networks)
step("Suche findet bashclub-test (gesichert)", any(n.ssid == "bashclub-test" and n.secured for n in networks))
wifi = {"dhcp": False, "mac": client.mac, "address": "10.99.0.2/24", "gateway": "", "dns": ["9.9.9.9"]}
error = live.connect(client, {**wifi, "wifi": {"ssid": "bashclub-test", "psk": network.wpa_psk("bashclub-test", "falsches-pw")}})
print(error)
step("falsches Passwort wird gemeldet", error != "")
error = live.connect(client, {**wifi, "wifi": {"ssid": "bashclub-test", "psk": network.wpa_psk("bashclub-test", "geheimwlan")}})
print(error)
step("richtiges Passwort verbindet", error == "")
step("Access Point per ping erreichbar", sh("ping", "-c", "2", "-W", "3", "10.99.0.1").returncode == 0)
step("Ethernet dabei getrennt", nic(eth.name).addresses == [])
step("zurück zu Ethernet", live.connect(eth, {"dhcp": True, "mac": eth.mac}) == "" and live.probe(gateway) == [])
print("NETZ-OK")
