"""Interaktiver Assistent: erzeugt dieselbe YAML-Datei wie für die
unbeaufsichtigte Installation (ein Weg, jede Installation wiederholbar).

Ablauf wie bei einem Betriebssystem üblich: Sprache, Land, Zeitzone,
Tastatur, Rechnername, Domain, Netz, Benutzer, Partitionierung, Zusammenfassung.
Jeder Schritt hat „Zurück“ (Knopf oder Esc); Eingaben bleiben im Zustand
erhalten, auch wenn der Assistent nach einem Abbruch neu beginnt. Die
Oberfläche ist austauschbar: WhiptailUI im Betrieb, in Tests eine Attrappe
mit vorgegebenen Antworten.
"""

import os
import re
import subprocess
import unicodedata
from pathlib import Path

import yaml

from bashclub_install import config as config_mod, network, plan, product, regions
from bashclub_install.disks import BY_PATH, KERNEL, human, rank
from bashclub_install.i18n import _, set_language

TITLE = product.NAME
# Bildmarke als Textgrafik (whiptail zeigt keine Bilder), Zeile oben links
# und Farben für whiptail aus product.env; die Konsolenpalette
# (CONSOLE_PALETTE, bashclub-installer-tui) legt die Markenfarben auf die
# Farbnamen, die whiptail kennt
LOGO = product.LOGO
BACKTITLE = product.BACKTITLE
NEWT_COLORS = product.NEWT_COLORS
USER_NAME = re.compile(r"[a-z_][a-z0-9_-]{0,31}")
HOSTNAME = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")
# Wie schema/install.schema.json (domain): Labels wie beim Rechnernamen, die
# letzte beginnt mit einem Buchstaben
DOMAIN = re.compile(r"(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)*[a-z]([a-z0-9-]{0,61}[a-z0-9])?")
TIME = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]")
OTHER, HIDDEN, RESCAN, RETRY = "__other__", "__hidden__", "__rescan__", "__retry__"


def _plain(text):
    """Ohne diakritische Zeichen: LÖSCHEN → LOSCHEN, USUŃ → USUN (andere Tastatur)."""
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def confirm_word():
    """Das Wort zum Bestätigen des Löschens, in der Sprache des Assistenten."""
    return _("LÖSCHEN")


class Cancelled(Exception):
    """Assistent verlassen (Zurück im ersten Schritt)."""


class Back(Exception):
    """Zurück zum vorigen Schritt (Knopf „Zurück“ oder Esc)."""


def _lines(text):
    """Zeilen im 100 Zeichen breiten Fenster (Umbruch bei 94 Zeichen Text)."""
    return sum(1 + len(line) // 94 for line in text.split("\n"))


class WhiptailUI:
    """Dialoge mit whiptail; „Zurück“ und Esc werfen Back."""

    def _run(self, args, yes=None, no=None):
        env = {**os.environ, "NEWT_COLORS": NEWT_COLORS}
        buttons = ["--ok-button", _("Weiter"), "--cancel-button", _("Zurück"),
                   "--yes-button", yes or _("Ja"), "--no-button", no or _("Nein")]
        result = subprocess.run(["whiptail", "--title", TITLE, "--backtitle", BACKTITLE, *buttons, *args],
                                stderr=subprocess.PIPE, text=True, env=env)
        return result.returncode, result.stderr.strip()

    def _value(self, args):
        code, value = self._run(args)
        if code != 0:
            raise Back()
        return value

    def message(self, text):
        """Meldung mit OK. --scrolltext nur, wenn der Text nicht passt: Mit
        Scrollbalken liegt der Fokus im Text, nicht auf OK (Enter wirkungslos)."""
        lines = _lines(text)
        scroll = ["--scrolltext"] if lines > 16 else []
        self._run(["--ok-button", _("OK"), *scroll, "--msgbox", text, str(min(24, lines + 7)), "100"])

    def info(self, text):
        """Hinweis ohne Warten (z. B. während einer Verbindung)."""
        self._run(["--infobox", text, "8", "100"])

    def ask(self, text, default=""):
        return self._value(["--inputbox", text, str(min(24, 10 + text.count("\n"))), "100", default])

    def password(self, text):
        return self._value(["--passwordbox", text, str(min(24, 10 + text.count("\n"))), "100"])

    def yesno(self, text, default_no=False, yes=None, no=None):
        """True/False; Esc wirft Back. Ohne --scrolltext: sonst liegt der Fokus
        im Textfeld, kein Knopf ist markiert und Enter tut nichts (gefunden im
        VM-Test 2026-10-24). Lange Texte gehören vorher in message()."""
        lines = _lines(text)
        code, _value = self._run([*(["--defaultno"] if default_no else []), "--yesno", text,
                                  str(min(22, lines + 7)), "100"], yes, no)
        if code == 255:
            raise Back()
        return code == 0

    def choose(self, text, options, default=None):
        """options: [(Schlüssel, Beschreibung)] → Schlüssel"""
        args = [item for key, desc in options for item in (key, desc)]
        preset = ["--default-item", default] if default else []
        return self._value(["--notags", *preset, "--menu", text, "22", "100", "12", *args])

    def choose_many(self, text, options, selected=()):
        args = [item for key, desc in options for item in (key, desc, "ON" if key in selected else "OFF")]
        return self._value(["--notags", "--separate-output", "--checklist", text, "20", "100", "10",
                            *args]).split()


class _Counting:
    """Zählt Rückfragen: Nur Schritte mit Rückfrage sind Ziel von „Zurück“."""

    ASKING = {"message", "ask", "password", "yesno", "choose", "choose_many"}

    def __init__(self, ui):
        self.ui, self.count = ui, 0

    def __getattr__(self, name):
        method = getattr(self.ui, name)
        if name in self.ASKING:
            self.count += 1
        return method


def _walk(steps, ui):
    """Schritte nacheinander; Back springt zum letzten Schritt, der etwas
    gefragt hat, oder (im ersten) nach außen."""
    index, history = 0, []
    while index < len(steps):
        before = ui.count
        try:
            steps[index]()
        except Back:
            if not history:
                raise
            index = history.pop()
            continue
        if ui.count != before:
            history.append(index)
        index += 1


def physical_disks(disks):
    """Eine Zeile je Platte: der lesbarste Name (by-id, nicht wwn-/eui-;
    ohne by-id der by-path-Name, sonst der Kernelname)."""
    by_path = {}
    for name, disk in sorted(disks.items()):
        if disk.path not in by_path or rank(name) < by_path[disk.path][0]:
            by_path[disk.path] = (rank(name), name, disk)
    return {name: disk for _, name, disk in sorted(by_path.values(), key=lambda t: t[1])}


def _label(name, disk):
    kind = "HDD" if disk.rotational else "SSD"
    state = _("in Benutzung") if disk.mounted else (_("belegt") if disk.in_use else _("leer"))
    hint = {BY_PATH: "  " + _("(ohne Seriennummer: Name nach Anschluss)"),
            KERNEL: "  " + _("(ohne festen Namen: Kernelname, kann sich ändern)")}.get(disk.kind, "")
    return f"{name.rsplit('/', 1)[1]}  {human(disk.size)} {kind} {disk.model}  [{state}]{hint}"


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


def _pick_pool(ui, available, allowed, text, previous=None):
    """Platten und Layout; previous: (Platten, Layout) als Vorauswahl.
    Zurück bei der Layout-Frage führt zur Plattenauswahl."""
    selected, layout = previous or ([], None)
    while True:
        chosen = ui.choose_many(text, [(n, _label(n, d)) for n, d in available.items()],
                                selected=[n for n in selected if n in available])
        options = _layouts(len(chosen), allowed)
        if not chosen or not options:
            ui.message(_("Für diese Auswahl gibt es kein passendes Layout. Bitte andere Platten wählen."))
            continue
        if len(options) == 1:
            return chosen, options[0][0]
        try:
            keys = [k for k, _desc in options]
            return chosen, ui.choose(_("Layout für {count} Platte(n):").format(count=len(chosen)), options,
                                     default=layout if layout in keys else None)
        except Back:
            selected = chosen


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


def _nic_label(nic):
    kind = _("WLAN") if nic.kind == network.WIFI else "Ethernet"
    link = _("Link") if nic.carrier else _("kein Link")
    addr = ", ".join(nic.addresses) or _("keine Adresse")
    return f"{nic.name}  {kind}  {nic.mac}  {nic.driver}  [{link}]  {addr}"


class _NetworkStep:
    """Netz in Teilschritten: Karte, WLAN, DHCP anzeigen/fest, Prüfung.
    Jede Verbindung gilt sofort im Live-System (NetworkManager); die
    übrigen Karten werden getrennt, fremde Default-Routen entfernt."""

    def __init__(self, ui, net, state):
        self.ui, self.net, self.state = ui, net, state
        self.previous = state.get("network", {})
        self.nic = self.wifi = self.result = None
        self.error = ""

    def run(self):
        nics = self.net.interfaces()
        if not nics:
            self.ui.message(_("Keine Netzwerkkarte gefunden. NetworkManager richtet Karten im installierten "
                              "System per DHCP ein."))
            self.state["network"] = {"dhcp": True}
            return
        self.nics = nics
        _walk([self.choose_nic, self.choose_wifi, self.connect, self.choose_mode, self.ask_static, self.check],
              self.ui)
        self.state["network"] = self.result

    def choose_nic(self):
        if len(self.nics) == 1:
            self.nic = self.nics[0]
            return
        preferred = next((n for n in self.nics if n.mac == self.previous.get("mac")), None) or next(
            (n for n in self.nics if n.addresses), None) or next((n for n in self.nics if n.carrier), self.nics[0])
        name = self.ui.choose(_("Netzwerkkarte für das System (die übrigen werden abgeschaltet):"),
                              [(n.name, _nic_label(n)) for n in self.nics], default=preferred.name)
        self.nic = next(n for n in self.nics if n.name == name)

    def choose_wifi(self):
        if self.nic.kind != network.WIFI:
            self.wifi = None
            return
        known = self.previous.get("wifi") or {}
        while True:
            self.ui.info(_("Suche WLANs …"))
            found = self.net.scan(self.nic.name)
            options = [(n.ssid, f"{n.ssid}  {n.signal}%  {n.security if n.secured else _('offen')}") for n in found]
            options += [(HIDDEN, _("Andere SSID eingeben …")), (RESCAN, _("Erneut suchen"))]
            choice = self.ui.choose(_("WLAN auf {name}:").format(name=self.nic.name), options,
                                    default=known.get("ssid") if any(n.ssid == known.get("ssid") for n in found)
                                    else None)
            if choice == RESCAN:
                continue
            if choice == HIDDEN:
                ssid = self.ui.ask(_("SSID:"), known.get("ssid", "")).strip()
                secured = True
            else:
                ssid, secured = choice, next(n for n in found if n.ssid == choice).secured
            if not ssid:
                continue
            self.wifi = {"ssid": ssid}
            if secured:
                self.wifi["psk"] = self._ask_psk(ssid, known.get("psk") if known.get("ssid") == ssid else None)
            return

    def _ask_psk(self, ssid, known):
        text = _("WLAN-Passwort für {ssid} (WPA2-Personal):").format(ssid=ssid)
        if known:
            text += "\n" + _("Leer lassen: bisheriges Passwort behalten.")
        while True:
            passphrase = self.ui.password(text)
            if not passphrase and known:
                return known
            try:
                return network.wpa_psk(ssid, passphrase)
            except ValueError as e:
                self.ui.message(str(e))

    def _settings(self, **extra):
        net = {"dhcp": True, "mac": self.nic.mac, **extra}
        if self.wifi:
            net["wifi"] = self.wifi
        return net

    def connect(self):
        """Erst per DHCP verbinden: zeigt die Werte und prüft das WLAN-Passwort."""
        self.ui.info(_("Verbinde {name} per DHCP …").format(name=self.nic.name))
        self.error = self.net.connect(self.nic, self._settings())
        self.nic = self.net.refresh(self.nic)

    def choose_mode(self):
        while True:
            dns = self.net.dns(self.nic.name)
            static_before = self.previous.get("mac") == self.nic.mac and not self.previous.get("dhcp", True)
            if self.nic.addresses:
                text = (_("{name} hat per DHCP bekommen:").format(name=self.nic.name) + "\n\n"
                        + f"  {_('Adresse')}: {', '.join(self.nic.addresses)}\n"
                        + f"  {_('Gateway')}: {self.nic.gateway or '-'}\n"
                        + f"  {_('DNS')}: {' '.join(dns) or '-'}\n\n"
                        + _("Übernehmen oder anpassen?"))
                options = [("dhcp", _("DHCP behalten")), ("static", _("Feste Adresse einstellen (vorbelegt)"))]
                default = "static" if static_before else "dhcp"
            else:
                text = (_("{name} hat keine Adresse per DHCP bekommen.").format(name=self.nic.name)
                        + (f"\n{self.error}" if self.error else "") + "\n\n"
                        + _("Feste Adresse einstellen oder erneut nach DHCP schauen?"))
                options = [("static", _("Feste Adresse einstellen")), (RETRY, _("Erneut prüfen"))]
                default = "static"
            choice = self.ui.choose(text, options, default=default)
            if choice == RETRY:
                self.connect()
                continue
            self.dns, self.mode = dns, choice
            self.result = self._settings() if choice == "dhcp" else None
            return

    def ask_static(self):
        """Feste Adresse eingeben, vorbelegt mit den bisherigen bzw. DHCP-Werten."""
        if self.mode == "dhcp":
            return
        # Vorbelegung: letzte Eingabe (auch nach „anders einstellen“), dann DHCP-Werte
        before = self.result or (self.previous if self.previous.get("mac") == self.nic.mac
                                 and "address" in self.previous else {})
        address = before.get("address") or (self.nic.addresses[0] if self.nic.addresses else "")
        gateway = before.get("gateway", self.nic.gateway)
        servers = " ".join(before.get("dns") or self.dns or network.DEFAULT_DNS)
        while True:
            address = self.ui.ask(_("Adresse mit Präfix (z. B. 192.168.10.5/24):"), address)
            gateway = self.ui.ask(_("Gateway (leer: keines):"), gateway)
            servers = self.ui.ask(_("DNS-Server (Leerzeichen getrennt):"), servers)
            try:
                static = {"address": network.parse_address(address),
                          "gateway": network.parse_ip(gateway) if gateway.strip() else "",
                          "dns": [network.parse_ip(d) for d in servers.split()]}
            except ValueError as e:
                self.ui.message(_("Ungültige Eingabe:") + f" {e}")
                continue
            if not static["dns"]:
                self.ui.message(_("Mindestens ein DNS-Server ist nötig."))
                continue
            settings = self._settings(**static)
            settings["dhcp"] = False
            self.ui.info(_("Verbinde {name} mit fester Adresse …").format(name=self.nic.name))
            error = self.net.connect(self.nic, settings)
            if error:
                self.ui.message(_("Verbindung fehlgeschlagen:") + f"\n\n{error}")
                continue
            self.result = settings
            return

    def check(self):
        gateway = self.result.get("gateway") if not self.result["dhcp"] else self.net.refresh(self.nic).gateway
        self.ui.info(_("Prüfe Verbindung …"))
        problems = self.net.probe(gateway)
        if problems and self.ui.yesno("\n".join(problems) + "\n\n"
                                      + _("Ohne Netz scheitert die Installation (Pakete kommen aus dem Internet).")
                                      + "\n" + _("Netz anders einstellen?")):
            raise Back()


class _Wizard:
    def __init__(self, ui, disks, state, hasher, keyboard, language, net, confirm,
                 kernel_lines=("stable",), boot_line=None):
        self.kernel_lines, self.boot_line = kernel_lines, boot_line
        self.ui, self.disks, self.state = ui, disks, state
        self.hasher, self.keyboard, self.net, self.confirm = hasher, keyboard, net, confirm
        self.language = state.get("language", language)
        self.available = {n: d for n, d in physical_disks(disks).items() if not d.mounted}
        if not self.available:
            raise config_mod.ConfigError(_("keine freie Platte gefunden"))

    def steps(self):
        return [self.language_step, self.country, self.timezone, self.keyboard_step, self.hostname,
                self.domain, self.network_step, self.user_name, self.user_password, self.updates, self.kernel_line, self.boot_pool, self.data_pools,
                self.wipe, *([self.summary_step] if self.confirm else [])]

    def language_step(self):
        options = [(code, name) for code, (name, _locale) in regions.LANGUAGES.items()]
        language = self.ui.choose(f"{LOGO}\n\nSprache / Language:", options,
                                  default=self.state.get("language", self.language))
        if language != self.state.get("language"):
            # Neue Sprache: Land, Zeitzone und Tastatur wieder vorschlagen
            for key in ("country", "timezone", "keyboard"):
                self.state.pop(key, None)
        self.state["language"] = language
        set_language(language)

    def country(self):
        language = self.state["language"]
        options = sorted(((code, regions.country_name(code, language)) for code in regions.COUNTRIES),
                         key=lambda o: o[1])
        country = self.ui.choose(_("Land (bestimmt Vorschläge für Zeitzone und Tastatur):"), options,
                                 default=self.state.get("country", regions.LANGUAGE_COUNTRY[language]))
        if country != self.state.get("country"):
            self.state.pop("timezone", None)
            self.state.pop("keyboard", None)
        self.state["country"] = country

    def timezone(self):
        zones = regions.COUNTRIES[self.state["country"]][1]
        current = self.state.get("timezone", zones[0])
        options = [(zone, zone) for zone in zones] + [(OTHER, _("Andere …"))]
        while True:
            zone = self.ui.choose(_("Zeitzone:"), options, default=current if current in zones else OTHER)
            if zone != OTHER:
                break
            try:
                zone = self.ui.choose(_("Zeitzone:"), [(z, z) for z in regions.european_timezones()],
                                      default=current)
                break
            except Back:
                continue
        self.state["timezone"] = zone

    def keyboard_step(self):
        language = self.state["language"]
        suggested = regions.COUNTRIES[self.state["country"]][2]
        others = sorted((k for k in regions.KEYBOARDS if k != suggested),
                        key=lambda k: regions.keyboard_name(k, language))
        options = [(k, regions.keyboard_name(k, language)) for k in [suggested, *others]]
        layout = self.ui.choose(_("Tastatur:"), options, default=self.state.get("keyboard", suggested))
        self.state["keyboard"] = layout
        self.state["locale"] = regions.locale_for(language, self.state["country"])
        (self.keyboard or apply_keyboard)(layout)

    def hostname(self):
        while True:
            # Vorschlag: bisherige Eingabe, sonst Voreinstellung (defaults.d), sonst debian
            preset = config_mod.defaults()[0].get("hostname")
            name = self.ui.ask(_("Rechnername (Hostname), auch mit Domain (z. B. srv1 oder srv1.firma.de):"),
                               self.state.get("hostname", preset if isinstance(preset, str) else "debian"))
            # Mit Domain eingegeben: aufteilen, die Domain belegt den nächsten Schritt vor
            short, dot, domain = name.strip().lower().rstrip(".").partition(".")
            if HOSTNAME.fullmatch(short) and (not dot or DOMAIN.fullmatch(f"{short}.{domain}")):
                self.state["hostname"] = short
                if dot:
                    self.state["domain"] = domain
                return
            self.ui.message(_("Ungültiger Rechnername: Kleinbuchstaben, Ziffern und -, höchstens 63 Zeichen."))

    def domain(self):
        """Domain für den FQDN (hostname -f); leer: nur der Kurzname wie bisher.
        Vorschlag: bisherige Eingabe, sonst Voreinstellung, sonst DHCP."""
        if "domain" in self.state:
            suggested = self.state["domain"]
        else:
            preset = config_mod.defaults()[0].get("domain")
            suggested = preset if isinstance(preset, str) else dhcp_domain(self.net or network.Live())
        host = self.state["hostname"]
        while True:
            domain = self.ui.ask(_("Domain des Servers (vollständiger Name {host}.<Domain>, leer: keine):")
                                 .format(host=host), suggested).strip().lower().rstrip(".")
            if not domain or DOMAIN.fullmatch(f"{host}.{domain}"):
                self.state["domain"] = domain
                return
            self.ui.message(_("Ungültige Domain: Kleinbuchstaben, Ziffern, - und Punkte, z. B. firma.de."))
            suggested = domain

    def network_step(self):
        _NetworkStep(self.ui, self.net or network.Live(), self.state).run()

    def user_name(self):
        user = (self.state.get("users") or [{}])[0]
        while True:
            name = self.ui.ask(_("Benutzer mit sudo-Rechten (root meldet sich nicht per Passwort an):"),
                               user.get("name", "admin")).strip()
            if USER_NAME.fullmatch(name) and name != "root":
                break
            self.ui.message(_("Ungültiger Name: Kleinbuchstaben, Ziffern, - und _, nicht root."))
        # SSH-Schlüssel nicht im Assistenten (ohne Zwischenablage nicht eintippbar):
        # nach der Installation per ssh-copy-id, oder in der Antwortdatei
        keep = user.get("password_hash") if user.get("name") == name else None
        self.state["users"] = [{"name": name, **({"password_hash": keep} if keep else {}), "sudo": True}]

    def user_password(self):
        user = self.state["users"][0]
        text = _("Passwort für {name} (mindestens 8 Zeichen):").format(name=user["name"])
        if user.get("password_hash"):
            text += "\n" + _("Leer lassen: bisheriges Passwort behalten.")
        while True:
            password = self.ui.password(text)
            if not password and user.get("password_hash"):
                return
            if len(password) < 8:
                self.ui.message(_("Das Passwort ist zu kurz."))
            elif self.ui.password(_("Passwort wiederholen:")) != password:
                self.ui.message(_("Die Passwörter stimmen nicht überein."))
            else:
                break
        self.state["users"] = [{"name": user["name"], "password_hash": (self.hasher or hash_password)(password),
                                "sudo": True}]

    def updates(self):
        """Pflicht: automatische Updates und Neustart (Vorschlag: Updates stündlich,
        Neustart nur wenn nötig zu einer festen Zeit). Die Update-Zeit fragt der
        Assistent nicht: stündlich, needrestart startet Dienste neu; täglich zu
        einer Uhrzeit geht über die Antwortdatei (updates.time)."""
        before = self.state.get("updates", {"auto": True, "reboot": "window"})
        options = [("window", _("Automatisch, Neustart nur wenn nötig zu einer festen Uhrzeit (empfohlen)")),
                   ("asap", _("Automatisch, Neustart sofort, wenn nötig")),
                   ("never", _("Automatisch, nie automatisch neu starten (nur Hinweis)")),
                   ("off", _("Keine automatischen Updates (nicht empfohlen)"))]
        mode = self.ui.choose(_("Updates: Neu gestartet wird nur, wenn ein Update es verlangt (z. B. neuer "
                                "Kernel), immer mit Probe-Boot und Rückfall."), options,
                              default=before["reboot"] if before["auto"] else "off")
        updates = {"auto": mode != "off", "reboot": "never" if mode == "off" else mode}
        if updates["auto"]:
            updates["time"] = before.get("time", "hourly")
        if mode == "window":
            updates["reboot_time"] = self._time(_("Uhrzeit für den Neustart, falls nötig (täglich, HH:MM):"),
                                                before.get("reboot_time", "04:30"))
        self.state["updates"] = updates

    def kernel_line(self):
        """Kernel-Linie: Über den Eintrag „neue Hardware“ gestartet
        (bashclub.kernel=current) ohne Frage aktuell; sonst Frage mit Vorgabe
        stable, aber nur, wenn die ISO beide Linien mitbringt."""
        if self.boot_line in self.kernel_lines:
            self.state["kernel_line"] = self.boot_line
            return
        if len(self.kernel_lines) < 2:
            self.state.pop("kernel_line", None)
            return
        options = [("stable", _("stable: Kernel und Firmware aus Debian stable (empfohlen)")),
                   ("current", _("aktuell: neuere Hardware, Kernel und Firmware aus backports"))]
        self.state["kernel_line"] = self.ui.choose(
            _("Kernel-Linie: stable für bewährte Hardware. aktuell nur, wenn der Kernel von stable "
              "die Hardware nicht erkennt (z. B. Netzwerkkarte, Grafik oder Platten-Controller "
              "fehlen); Kernel und Firmware kommen dann aus Debian backports."),
            options, default=self.state.get("kernel_line", "stable"))

    def _time(self, text, default):
        while True:
            value = self.ui.ask(text, default).strip()
            if TIME.fullmatch(value):
                return value
            self.ui.message(_("Ungültige Uhrzeit: bitte HH:MM, z. B. 04:30."))

    def boot_pool(self):
        before = next((p for p in self.state.get("pools", []) if p.get("boot")), None)
        text = (_("Boot-Pool (System): Platten wählen. Jede bekommt eine EFI-Partition.") + "\n"
                + _("Layout nach Anzahl: 1 Platte → Single, 2 oder 3 → Mirror (automatisch);\n"
                    "ab 4 (gerade Anzahl) Auswahl Mirror oder RAID10."))
        chosen, layout = _pick_pool(self.ui, self.available, boot_layouts(), text,
                                    (before["disks"], before["layout"]) if before else None)
        data = [p for p in self.state.get("pools", []) if not p.get("boot")]
        self.state["pools"] = [{"name": "rpool", "boot": True, "layout": layout, "disks": chosen}, *data]

    def data_pools(self):
        """Datenpools aus den übrigen Platten; Zurück in einem Pool beginnt
        die Datenpools von vorn (mit den bisherigen Werten vorbelegt)."""
        boot = self.state["pools"][0]
        before = [p for p in self.state["pools"][1:]]
        while True:
            available = {n: d for n, d in self.available.items() if n not in boot["disks"]}
            pools = []
            try:
                while available:
                    old = before[len(pools)] if len(pools) < len(before) else None
                    try:
                        more = self.ui.yesno(_("Weiteren Datenpool aus den übrigen Platten anlegen?"),
                                             default_no=old is None)
                    except Back:
                        if not pools:
                            raise
                        raise _Restart(pools.pop()) from None
                    if not more:
                        break
                    pools.append(self._data_pool(available, old, len(pools) + 1))
                    for disk in pools[-1]["disks"]:
                        del available[disk]
            except _Restart as restart:
                before = pools + [restart.draft] + before[len(pools) + 1:]
                continue
            self.state["pools"] = [boot, *pools]
            return

    def _data_pool(self, available, old, number):
        """Ein Datenpool; bei Zurück bleiben die bisherigen Eingaben als Entwurf."""
        draft = dict(old or {})
        try:
            draft["name"] = self.ui.ask(_("Name des Pools:"), draft.get("name")
                                        or ("tank" if number == 1 else f"data{number}"))
            text = (_("Platten für Pool {name}:").format(name=draft["name"]) + "\n"
                    + _("Layout nach Anzahl: 1 → Single, 2 → Mirror (automatisch); ab 3 Auswahl,\n"
                        "u. a. RAIDZ1 (ab 3), RAIDZ2 (ab 4), RAIDZ3 (ab 5), RAID10 (ab 4, gerade)."))
            draft["disks"], draft["layout"] = _pick_pool(self.ui, available, data_layouts(), text,
                                                         (draft.get("disks", []), draft.get("layout")))
            draft["mountpoint"] = self.ui.ask(_("Mountpoint von {name}:").format(name=draft["name"]),
                                              draft.get("mountpoint") or f"/{draft['name']}")
        except Back:
            raise _Restart(draft) from None
        return {k: draft[k] for k in ("name", "layout", "disks", "mountpoint")}

    def wipe(self):
        self.state.pop("wipe", None)
        used = [n for pool in self.state["pools"] for n in pool["disks"] if self.disks[n].in_use]
        if not used:
            return
        listing = "\n".join(f"  {n}: {'; '.join(self.disks[n].in_use)}" for n in used)
        word = confirm_word()
        while True:
            answer = self.ui.ask(_("Diese Platten sind belegt und werden GELÖSCHT:") + f"\n{listing}\n\n"
                                 + _("Zum Bestätigen {word} eintippen:").format(word=word))
            if _plain(answer.strip()) == _plain(word):
                self.state["wipe"] = True
                return
            self.ui.message(_("Nicht bestätigt. {word} eintippen oder Zurück wählen.").format(word=word))

    def summary_step(self):
        ok, text = summary(config(self.state), self.disks)
        if not ok:
            self.ui.message(_("Die Konfiguration hat Fehler:") + f"\n\n{text}")
            raise Back()
        self.ui.message(_("Zusammenfassung") + f"\n\n{text}")
        if not self.ui.yesno(_("Jetzt installieren?") + "\n\n" + _("Die gewählten Platten werden GELÖSCHT."),
                             default_no=True, yes=_("Installieren"), no=_("Zurück")):
            raise Back()


class _Restart(Exception):
    """Datenpools von vorn (intern); draft: angefangener Pool als Vorbelegung."""

    def __init__(self, draft):
        super().__init__()
        self.draft = draft


def dhcp_domain(net):
    """Domain aus DHCP als Vorschlag; .local (mDNS) und Ungültiges nicht."""
    try:
        domain = net.domain()
    except (AttributeError, OSError):
        return ""
    if not DOMAIN.fullmatch(domain) or domain == "local" or domain.endswith(".local"):
        return ""
    return domain


def config(state):
    """Konfiguration aus dem Zustand des Assistenten (Reihenfolge wie in der YAML)."""
    keys = ("language", "country", "timezone", "keyboard", "locale", "hostname", "domain", "network", "users", "updates",
            "kernel_line", "pools", "wipe")
    return {"version": 1, **{k: state[k] for k in keys if k in state}}


def run(ui, disks, hasher=None, keyboard=None, language="de", net=None, state=None, confirm=False,
        kernel_lines=("stable",), boot_line=None):
    """Fragt alles ab und gibt die Konfiguration (dict) zurück.
    language: Vorauswahl, z. B. aus dem Bootmenü (locales=… auf der
    Befehlszeile). state: dict, das die Eingaben über Abbrüche hinweg hält.
    confirm: am Ende Zusammenfassung mit „Installieren“/„Zurück“.
    kernel_lines: Kernel-Linien auf der ISO (install.kernel_lines); boot_line:
    Linie aus dem Bootmenü (config.boot_kernel_line)."""
    state = {} if state is None else state
    counting = _Counting(ui)
    wizard = _Wizard(counting, disks, state, hasher, keyboard, language, net, confirm, kernel_lines, boot_line)
    try:
        _walk(wizard.steps(), counting)
    except Back:
        raise Cancelled() from None
    return config(state)


def network_text(net):
    where = net.get("mac") or _("alle Ethernet-Karten")
    if net.get("wifi"):
        where = f"{_('WLAN')} {net['wifi']['ssid']}, {where}"
    if net["dhcp"]:
        return f"DHCP ({where})"
    gateway = f", {_('Gateway')} {net['gateway']}" if net.get("gateway") else ""
    return f"{net['address']}{gateway}, DNS {' '.join(net['dns'])} ({where})"


def updates_text(updates):
    if not updates["auto"]:
        return _("nicht automatisch")
    reboot = {"window": _("Neustart bei Bedarf um {time}").format(time=updates["reboot_time"]),
              "asap": _("Neustart bei Bedarf sofort"),
              "never": _("kein automatischer Neustart")}[updates["reboot"]]
    if updates["time"] == "hourly":
        return _("stündlich") + f", {reboot}"
    return _("täglich um {time}").format(time=updates["time"]) + f", {reboot}"


def kernel_line_text(line):
    return {"stable": _("stable"), "current": _("aktuell (Kernel und Firmware aus backports)")}[line]


def summary(cfg, disks):
    """Prüfung und Plan als Text für die Abschlussanzeige; (ok, Text)."""
    checked, findings = config_mod.check(cfg, disks)
    lines = [str(f) for f in findings]
    ok = not any(f.level == config_mod.ERROR for f in findings)
    if ok:
        lines += [f"{_('Sprache')}: {regions.LANGUAGES[checked['language']][0]} · {_('Zeitzone')}: "
                  f"{checked['timezone']} · {_('Tastatur')}: {checked['keyboard']}",
                  f"{_('Rechnername')}: {checked['hostname']}"
                  + (f".{checked['domain']}" if checked.get("domain") else "") + f" · {_('Benutzer')}: "
                  + ", ".join(u["name"] for u in checked["users"]),
                  f"{_('Netz')}: {network_text(checked['network'])}",
                  f"{_('Updates')}: {updates_text(checked['updates'])} · {_('Kernel-Linie')}: "
                  f"{kernel_line_text(checked['kernel_line'])}", ""]
        lines += [f"* {s.text}" for s in plan.build(checked, disks) if s.text]
    return ok, "\n".join(lines)


def save(cfg, path):
    with open(path, "w") as f:
        f.write("# Erzeugt von bashclub-install wizard; mit validate/plan/install nutzbar\n")
        yaml.safe_dump(cfg, f, allow_unicode=True, sort_keys=False)
