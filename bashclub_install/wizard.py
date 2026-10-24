"""Interaktiver Assistent: erzeugt dieselbe YAML-Datei wie für die
unbeaufsichtigte Installation (ein Weg, jede Installation wiederholbar).

Ablauf wie bei einem Betriebssystem üblich: Sprache, Land, Zeitzone,
Tastatur, Rechnername und Netz, Benutzer, Partitionierung. Die Oberfläche
ist austauschbar: WhiptailUI im Betrieb, in Tests eine Attrappe mit
vorgegebenen Antworten.
"""

import os
import re
import subprocess
import unicodedata
from pathlib import Path

import yaml

from bashclub_install import config as config_mod, network, plan, regions
from bashclub_install.disks import human
from bashclub_install.i18n import _, set_language

TITLE = "Debian bashclub Edition"
# Bildmarke als Textgrafik (whiptail zeigt keine Bilder)
LOGO = """\
   ╭───────╮
   │  >_   │   bashclub
   ╰───────╯   Debian bashclub Edition"""
BACKTITLE = ">_ bashclub  ·  Debian bashclub Edition"
# Farben für whiptail; die Konsolenpalette legt die Markenfarben auf diese
# Namen (bashclub-installer-tui): black #2a2c30, blue #3b3e44 (Grafit),
# brown #f07d1a (Orange), lightgray #b8bbc0
NEWT_COLORS = ("root=lightgray,black roottext=brown,black window=white,blue border=lightgray,blue "
               "shadow=black,black title=brown,blue textbox=white,blue button=white,black "
               "actbutton=black,brown compactbutton=white,blue listbox=white,blue actlistbox=black,brown "
               "sellistbox=brown,blue actsellistbox=black,brown checkbox=white,blue actcheckbox=black,brown "
               "entry=white,black disentry=lightgray,black label=white,blue emptyscale=,black "
               "fullscale=,brown helpline=lightgray,black")
USER_NAME = re.compile(r"[a-z_][a-z0-9_-]{0,31}")
OTHER = "__other__"


def _plain(text):
    """Ohne diakritische Zeichen: LÖSCHEN → LOSCHEN, USUŃ → USUN (andere Tastatur)."""
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def confirm_word():
    """Das Wort zum Bestätigen des Löschens, in der Sprache des Assistenten."""
    return _("LÖSCHEN")


class Cancelled(Exception):
    pass


class WhiptailUI:
    """Dialoge mit whiptail; Abbrechen wirft Cancelled."""

    def _run(self, args):
        env = {**os.environ, "NEWT_COLORS": NEWT_COLORS}
        buttons = ["--ok-button", _("OK"), "--cancel-button", _("Abbrechen"),
                   "--yes-button", _("Ja"), "--no-button", _("Nein")]
        result = subprocess.run(["whiptail", "--title", TITLE, "--backtitle", BACKTITLE, *buttons, *args],
                                stderr=subprocess.PIPE, text=True, env=env)
        if result.returncode != 0:
            raise Cancelled()
        return result.stderr.strip()

    def message(self, text):
        self._run(["--scrolltext", "--msgbox", text, "24", "100"])

    def ask(self, text, default=""):
        return self._run(["--inputbox", text, str(min(24, 10 + text.count("\n"))), "100", default])

    def password(self, text):
        return self._run(["--passwordbox", text, "10", "100"])

    def yesno(self, text, default_no=False):
        try:
            self._run([*(["--defaultno"] if default_no else []), "--yesno", text, "14", "100"])
            return True
        except Cancelled:
            return False

    def choose(self, text, options, default=None):
        """options: [(Schlüssel, Beschreibung)] → Schlüssel"""
        args = [item for key, desc in options for item in (key, desc)]
        preset = ["--default-item", default] if default else []
        return self._run(["--notags", *preset, "--menu", text, "22", "100", "12", *args])

    def choose_many(self, text, options):
        args = [item for key, desc in options for item in (key, desc, "OFF")]
        return self._run(["--notags", "--separate-output", "--checklist", text, "20", "100", "10",
                          *args]).split()


def physical_disks(disks):
    """Eine Zeile je Platte: der lesbarste by-id-Name (nicht wwn-/eui-)."""
    by_path = {}
    for name, disk in sorted(disks.items()):
        short = name.rsplit("/", 1)[1]
        rank = 1 if short.startswith(("wwn-", "nvme-eui.", "nvme-nvme.")) else 0
        if disk.path not in by_path or rank < by_path[disk.path][0]:
            by_path[disk.path] = (rank, name, disk)
    return {name: disk for _, name, disk in sorted(by_path.values(), key=lambda t: t[1])}


def _label(name, disk):
    kind = "HDD" if disk.rotational else "SSD"
    state = _("in Benutzung") if disk.mounted else (_("belegt") if disk.in_use else _("leer"))
    return f"{name.rsplit('/', 1)[1]}  {human(disk.size)} {kind} {disk.model}  [{state}]"


def boot_layouts():
    return {"single": _("eine Platte"), "mirror": _("Spiegel über alle Platten"),
            "raid10": _("gestreifte 2er-Spiegel")}


def data_layouts():
    return {**boot_layouts(), "raidz1": _("RAIDZ1 (eine Platte darf ausfallen)"),
            "raidz2": _("RAIDZ2 (zwei Platten dürfen ausfallen)"),
            "raidz3": _("RAIDZ3 (drei Platten dürfen ausfallen)")}


def _layouts(count, allowed):
    usable = {"single": count == 1, "mirror": count >= 2, "raid10": count >= 4 and count % 2 == 0,
              "raidz1": count >= 3, "raidz2": count >= 4, "raidz3": count >= 5}
    return [(key, desc) for key, desc in allowed.items() if usable[key]]


def _pick_pool(ui, available, allowed, text):
    while True:
        chosen = ui.choose_many(text, [(n, _label(n, d)) for n, d in available.items()])
        options = _layouts(len(chosen), allowed)
        if chosen and options:
            break
        ui.message(_("Für diese Auswahl gibt es kein passendes Layout. Bitte andere Platten wählen."))
    layout = options[0][0] if len(options) == 1 else ui.choose(
        _("Layout für {count} Platte(n):").format(count=len(chosen)), options)
    return chosen, layout


def apply_keyboard(layout):
    """Layout sofort auf der Konsole des Live-Systems setzen (console-setup)."""
    base, variant = regions.split_keyboard(layout)
    path = Path("/etc/default/keyboard")
    text = path.read_text() if path.exists() else ""
    lines = [line for line in text.splitlines() if not line.startswith(("XKBLAYOUT=", "XKBVARIANT="))]
    path.write_text("\n".join([*lines, f'XKBLAYOUT="{base}"', f'XKBVARIANT="{variant}"']) + "\n")
    subprocess.run(["setupcon", "--force", "--keyboard-only"], check=False)


def hash_password(password):
    """SHA-512-crypt per openssl (Python 3.13 hat kein crypt-Modul mehr)."""
    result = subprocess.run(["openssl", "passwd", "-6", "-stdin"], input=password + "\n",
                            capture_output=True, text=True, check=True)
    return result.stdout.strip()


def _ask_language(ui, default):
    options = [(code, name) for code, (name, _locale) in regions.LANGUAGES.items()]
    language = ui.choose(f"{LOGO}\n\nSprache / Language:", options, default=default)
    set_language(language)
    return language


def _ask_country(ui, language):
    options = sorted(((code, regions.country_name(code, language)) for code in regions.COUNTRIES),
                     key=lambda o: o[1])
    return ui.choose(_("Land (bestimmt Vorschläge für Zeitzone und Tastatur):"), options,
                     default=regions.LANGUAGE_COUNTRY[language])


def _ask_timezone(ui, country):
    zones = regions.COUNTRIES[country][1]
    options = [(zone, zone) for zone in zones] + [(OTHER, _("Andere …"))]
    zone = ui.choose(_("Zeitzone:"), options, default=zones[0])
    if zone == OTHER:
        zone = ui.choose(_("Zeitzone:"), [(z, z) for z in regions.european_timezones()], default=zones[0])
    return zone


def _ask_keyboard(ui, country, language):
    suggested = regions.COUNTRIES[country][2]
    others = sorted((k for k in regions.KEYBOARDS if k != suggested),
                    key=lambda k: regions.keyboard_name(k, language))
    options = [(k, regions.keyboard_name(k, language)) for k in [suggested, *others]]
    return ui.choose(_("Tastatur:"), options, default=suggested)


def _ask_user(ui, hasher):
    while True:
        name = ui.ask(_("Benutzer mit sudo-Rechten (root meldet sich nicht per Passwort an):"), "admin").strip()
        if USER_NAME.fullmatch(name) and name != "root":
            break
        ui.message(_("Ungültiger Name: Kleinbuchstaben, Ziffern, - und _, nicht root."))
    while True:
        password = ui.password(_("Passwort für {name} (mindestens 8 Zeichen):").format(name=name))
        if len(password) < 8:
            ui.message(_("Das Passwort ist zu kurz."))
        elif ui.password(_("Passwort wiederholen:")) != password:
            ui.message(_("Die Passwörter stimmen nicht überein."))
        else:
            break
    # SSH-Schlüssel nicht im Assistenten (ohne Zwischenablage nicht eintippbar):
    # nach der Installation per ssh-copy-id, oder in der Antwortdatei
    return {"name": name, "password_hash": hasher(password), "sudo": True}


def _nic_label(nic):
    link = _("Link") if nic.carrier else _("kein Link")
    addr = ", ".join(nic.addresses) or _("keine Adresse")
    return f"{nic.name}  {nic.mac}  {nic.driver}  [{link}]  {addr}"


def _ask_nic(ui, nics):
    if len(nics) == 1:
        return nics[0]
    preferred = next((n for n in nics if n.addresses), next((n for n in nics if n.carrier), nics[0]))
    name = ui.choose(_("Netzwerkkarte für das System:"), [(n.name, _nic_label(n)) for n in nics],
                     default=preferred.name)
    return next(n for n in nics if n.name == name)


def _ask_static(ui, nic, dns):
    """Feste Adresse eingeben, mit den DHCP-Werten vorbelegt; erst gültige Werte zurück."""
    address = nic.addresses[0] if nic.addresses else ""
    gateway, servers = nic.gateway, " ".join(dns or network.DEFAULT_DNS)
    while True:
        address = ui.ask(_("Adresse mit Präfix (z. B. 192.168.10.5/24):"), address)
        gateway = ui.ask(_("Gateway (leer: keines):"), gateway)
        servers = ui.ask(_("DNS-Server (Leerzeichen getrennt):"), servers)
        try:
            result = {"address": network.parse_address(address),
                      "gateway": network.parse_ip(gateway) if gateway.strip() else "",
                      "dns": [network.parse_ip(d) for d in servers.split()]}
        except ValueError as e:
            ui.message(_("Ungültige Eingabe:") + f" {e}")
            continue
        if not result["dns"]:
            ui.message(_("Mindestens ein DNS-Server ist nötig."))
            continue
        return result


def _ask_network(ui, net):
    """Karte wählen, DHCP-Werte zeigen, auf Wunsch fest einstellen; die Werte
    gelten sofort im Live-System und werden geprüft."""
    while True:
        nics = net.interfaces()
        if not nics:
            ui.message(_("Keine Netzwerkkarte gefunden. Das System bekommt DHCP auf allen Ethernet-Karten."))
            return {"dhcp": True}
        nic = _ask_nic(ui, nics)
        dns = net.dns()
        if nic.addresses:
            text = (_("{name} hat per DHCP bekommen:").format(name=nic.name) + "\n\n"
                    + f"  {_('Adresse')}: {', '.join(nic.addresses)}\n"
                    + f"  {_('Gateway')}: {nic.gateway or '-'}\n"
                    + f"  {_('DNS')}: {' '.join(dns) or '-'}\n\n"
                    + _("Übernehmen oder anpassen?"))
            options = [("dhcp", _("DHCP behalten")), ("static", _("Feste Adresse einstellen (vorbelegt)"))]
            default = "dhcp"
        else:
            text = (_("{name} hat keine Adresse per DHCP bekommen.").format(name=nic.name) + "\n\n"
                    + _("Feste Adresse einstellen oder erneut nach DHCP schauen?"))
            options = [("static", _("Feste Adresse einstellen")), ("retry", _("Erneut prüfen"))]
            default = "static"
        choice = ui.choose(text, options, default=default)
        if choice == "retry":
            continue
        if choice == "dhcp":
            result = {"dhcp": True, "mac": nic.mac}
            gateway = nic.gateway
        else:
            static = _ask_static(ui, nic, dns)
            net.apply_static(nic.name, static["address"], static["gateway"], static["dns"])
            result = {"dhcp": False, "mac": nic.mac, **static}
            gateway = static["gateway"]
        problems = net.probe(gateway)
        if not problems:
            return result
        if not ui.yesno("\n".join(problems) + "\n\n"
                        + _("Ohne Netz scheitert die Installation (Pakete kommen aus dem Internet).") + "\n"
                        + _("Netz anders einstellen?")):
            return result
        if choice == "static":
            net.apply_dhcp(nic.name)


def run(ui, disks, hasher=None, keyboard=None, language="de", net=None):
    """Fragt alles ab und gibt die Konfiguration (dict) zurück. language:
    Vorauswahl, z. B. aus dem Bootmenü (locales=… auf der Befehlszeile)."""
    available = {n: d for n, d in physical_disks(disks).items() if not d.mounted}
    if not available:
        raise config_mod.ConfigError(_("keine freie Platte gefunden"))
    language = _ask_language(ui, language)
    country = _ask_country(ui, language)
    timezone = _ask_timezone(ui, country)
    layout = _ask_keyboard(ui, country, language)
    (keyboard or apply_keyboard)(layout)
    cfg = {"version": 1, "language": language, "country": country, "timezone": timezone,
           "keyboard": layout, "locale": regions.locale_for(language, country)}
    cfg["hostname"] = ui.ask(_("Rechnername (Hostname):"), "debian")

    cfg["network"] = _ask_network(ui, net or network.Live())
    cfg["users"] = [_ask_user(ui, hasher or hash_password)]

    cfg["pools"] = []
    boot_text = (_("Boot-Pool (System): Platten wählen. Jede bekommt eine EFI-Partition.") + "\n"
                 + _("Layout nach Anzahl: 1 Platte → Single, 2 oder 3 → Mirror (automatisch);\n"
                     "ab 4 (gerade Anzahl) Auswahl Mirror oder RAID10."))
    chosen, layout = _pick_pool(ui, available, boot_layouts(), boot_text)
    cfg["pools"].append({"name": "rpool", "boot": True, "layout": layout, "disks": chosen})
    for name in chosen:
        del available[name]

    while available and ui.yesno(_("Weiteren Datenpool aus den übrigen Platten anlegen?")):
        default = "tank" if len(cfg["pools"]) == 1 else f"data{len(cfg['pools'])}"
        name = ui.ask(_("Name des Pools:"), default)
        data_text = (_("Platten für Pool {name}:").format(name=name) + "\n"
                     + _("Layout nach Anzahl: 1 → Single, 2 → Mirror (automatisch); ab 3 Auswahl,\n"
                         "u. a. RAIDZ1 (ab 3), RAIDZ2 (ab 4), RAIDZ3 (ab 5), RAID10 (ab 4, gerade)."))
        chosen, layout = _pick_pool(ui, available, data_layouts(), data_text)
        mountpoint = ui.ask(_("Mountpoint von {name}:").format(name=name), f"/{name}")
        cfg["pools"].append({"name": name, "layout": layout, "disks": chosen, "mountpoint": mountpoint})
        for disk in chosen:
            del available[disk]

    used = [n for pool in cfg["pools"] for n in pool["disks"] if disks[n].in_use]
    if used:
        listing = "\n".join(f"  {n}: {'; '.join(disks[n].in_use)}" for n in used)
        word = confirm_word()
        answer = ui.ask(_("Diese Platten sind belegt und werden GELÖSCHT:") + f"\n{listing}\n\n"
                        + _("Zum Bestätigen {word} eintippen:").format(word=word))
        if _plain(answer.strip()) != _plain(word):
            raise Cancelled()
        cfg["wipe"] = True
    return cfg


def summary(cfg, disks):
    """Prüfung und Plan als Text für die Abschlussanzeige; (ok, Text)."""
    checked, findings = config_mod.check(cfg, disks)
    lines = [str(f) for f in findings]
    ok = not any(f.level == config_mod.ERROR for f in findings)
    if ok:
        lines += [f"{_('Sprache')}: {regions.LANGUAGES[checked['language']][0]} · {_('Zeitzone')}: "
                  f"{checked['timezone']} · {_('Tastatur')}: {checked['keyboard']}",
                  f"{_('Rechnername')}: {checked['hostname']} · {_('Benutzer')}: "
                  + ", ".join(u["name"] for u in checked["users"]),
                  f"{_('Netz')}: {network_text(checked['network'])}", ""]
        lines += [f"* {s.text}" for s in plan.build(checked, disks) if s.text]
    return ok, "\n".join(lines)


def network_text(net):
    where = net.get("mac") or _("alle Ethernet-Karten")
    if net["dhcp"]:
        return f"DHCP ({where})"
    gateway = f", {_('Gateway')} {net['gateway']}" if net.get("gateway") else ""
    return f"{net['address']}{gateway}, DNS {' '.join(net['dns'])} ({where})"


def save(cfg, path):
    with open(path, "w") as f:
        f.write("# Erzeugt von bashclub-install wizard; mit validate/plan/install nutzbar\n")
        yaml.safe_dump(cfg, f, allow_unicode=True, sort_keys=False)
