"""Interaktiver Assistent: erzeugt dieselbe YAML-Datei wie für die
unbeaufsichtigte Installation (ein Weg, jede Installation wiederholbar).

Die Oberfläche ist austauschbar: WhiptailUI im Betrieb, in Tests eine
Attrappe mit vorgegebenen Antworten.
"""

import os
import re
import subprocess
from pathlib import Path

import yaml

from bashclub_install import config as config_mod, plan
from bashclub_install.disks import human

TITLE = "Debian bashclub Edition"
BOOT_LAYOUTS = {"single": "eine Platte", "mirror": "Spiegel über alle Platten",
                "raid10": "gestreifte 2er-Spiegel"}
DATA_LAYOUTS = {**BOOT_LAYOUTS, "raidz1": "RAIDZ1 (eine Platte darf ausfallen)",
                "raidz2": "RAIDZ2 (zwei Platten dürfen ausfallen)",
                "raidz3": "RAIDZ3 (drei Platten dürfen ausfallen)"}


CONFIRM = "LÖSCHEN"


USER_NAME = re.compile(r"[a-z_][a-z0-9_-]{0,31}")
KEY_PREFIXES = ("ssh-", "ecdsa-", "sk-")


class Cancelled(Exception):
    pass


class WhiptailUI:
    """Dialoge mit whiptail; Abbrechen wirft Cancelled."""

    def _run(self, args):
        env = {**os.environ, "NEWT_COLORS": NEWT_COLORS}
        result = subprocess.run(["whiptail", "--title", TITLE, "--backtitle", BACKTITLE, *args],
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

    def yesno(self, text):
        try:
            self._run(["--yesno", text, "14", "100"])
            return True
        except Cancelled:
            return False

    def choose(self, text, options):
        """options: [(Schlüssel, Beschreibung)] → Schlüssel"""
        args = [item for key, desc in options for item in (key, desc)]
        return self._run(["--notags", "--menu", text, "20", "100", "10", *args])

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
    state = "in Benutzung" if disk.mounted else ("belegt" if disk.in_use else "leer")
    return f"{name.rsplit('/', 1)[1]}  {human(disk.size)} {kind} {disk.model}  [{state}]"


# Was bei welcher Anzahl Platten entsteht; steht über der Plattenauswahl
BOOT_RULES = ("Layout nach Anzahl: 1 Platte → Single, 2 oder 3 → Mirror (automatisch);\n"
              "ab 4 (gerade Anzahl) Auswahl Mirror oder RAID10.")
DATA_RULES = ("Layout nach Anzahl: 1 → Single, 2 → Mirror (automatisch); ab 3 Auswahl,\n"
              "u. a. RAIDZ1 (ab 3), RAIDZ2 (ab 4), RAIDZ3 (ab 5), RAID10 (ab 4, gerade).")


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
        ui.message("Für diese Auswahl gibt es kein passendes Layout. Bitte andere Platten wählen.")
    layout = options[0][0] if len(options) == 1 else ui.choose(
        f"Layout für {len(chosen)} Platte(n):", options)
    return chosen, layout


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

KEYBOARDS = [("de", "Deutsch"), ("us", "English (US)"), ("ch", "Deutsch (Schweiz)")]


def apply_keyboard(layout):
    """Layout sofort auf der Konsole des Live-Systems setzen (console-setup)."""
    path = Path("/etc/default/keyboard")
    text = path.read_text() if path.exists() else ""
    lines = [line for line in text.splitlines() if not line.startswith(("XKBLAYOUT=", "XKBVARIANT="))]
    path.write_text("\n".join([*lines, f'XKBLAYOUT="{layout}"', 'XKBVARIANT=""']) + "\n")
    subprocess.run(["setupcon", "--force", "--keyboard-only"], check=False)


def hash_password(password):
    """SHA-512-crypt per openssl (Python 3.13 hat kein crypt-Modul mehr)."""
    result = subprocess.run(["openssl", "passwd", "-6", "-stdin"], input=password + "\n",
                            capture_output=True, text=True, check=True)
    return result.stdout.strip()


def fetch_keys(url):
    import urllib.request
    with urllib.request.urlopen(url, timeout=15) as response:
        return response.read().decode()


def _keys(text):
    return [line.strip() for line in text.splitlines() if line.strip().startswith(KEY_PREFIXES)]


def _ask_user(ui, hasher, fetch):
    while True:
        name = ui.ask("Benutzer mit sudo-Rechten (root meldet sich nicht per Passwort an):", "admin").strip()
        if USER_NAME.fullmatch(name) and name != "root":
            break
        ui.message("Ungültiger Name: Kleinbuchstaben, Ziffern, - und _, nicht root.")
    while True:
        password = ui.password(f"Passwort für {name} (mindestens 8 Zeichen):")
        if len(password) < 8:
            ui.message("Das Passwort ist zu kurz.")
        elif ui.password("Passwort wiederholen:") != password:
            ui.message("Die Passwörter stimmen nicht überein.")
        else:
            break
    user = {"name": name, "password_hash": hasher(password), "sudo": True}
    while True:
        answer = ui.ask("SSH-Schlüssel (optional): Schlüssel, URL (z. B. https://github.com/<name>.keys)\n"
                        "oder leer lassen und später mit ssh-copy-id hinzufügen:").strip()
        if not answer:
            return user
        if answer.startswith(("http://", "https://")):
            try:
                keys = _keys(fetch(answer))
            except OSError as e:
                ui.message(f"{answer} nicht abrufbar: {e}")
                continue
            if not keys:
                ui.message(f"Unter {answer} steht kein SSH-Schlüssel.")
                continue
        else:
            keys = _keys(answer)
            if not keys:
                ui.message("Das ist kein SSH-Schlüssel (beginnt mit ssh-, ecdsa- oder sk-).")
                continue
        user["ssh_authorized_keys"] = keys
        return user


def run(ui, disks, hasher=None, fetch=None, keyboard=None):
    """Fragt alles ab und gibt die Konfiguration (dict) zurück."""
    available = {n: d for n, d in physical_disks(disks).items() if not d.mounted}
    if not available:
        raise config_mod.ConfigError("keine freie Platte gefunden")
    layout = ui.choose(f"{LOGO}\n\nTastatur / Keyboard:", KEYBOARDS)
    (keyboard or apply_keyboard)(layout)
    cfg = {"version": 1, "keyboard": layout, "hostname": ui.ask("Hostname:", "debian"), "pools": []}

    chosen, layout = _pick_pool(ui, available, BOOT_LAYOUTS,
                                f"Boot-Pool (System): Platten wählen. Jede bekommt eine EFI-Partition.\n{BOOT_RULES}")
    cfg["pools"].append({"name": "rpool", "boot": True, "layout": layout, "disks": chosen})
    for name in chosen:
        del available[name]

    while available and ui.yesno("Weiteren Datenpool aus den übrigen Platten anlegen?"):
        name = ui.ask("Name des Pools:", "tank" if len(cfg["pools"]) == 1 else f"daten{len(cfg['pools'])}")
        chosen, layout = _pick_pool(ui, available, DATA_LAYOUTS, f"Platten für Pool {name}:\n{DATA_RULES}")
        mountpoint = ui.ask(f"Mountpoint von {name}:", f"/{name}")
        cfg["pools"].append({"name": name, "layout": layout, "disks": chosen, "mountpoint": mountpoint})
        for disk in chosen:
            del available[disk]

    if ui.yesno("Netzwerk per DHCP?"):
        cfg["network"] = {"dhcp": True}
    else:
        cfg["network"] = {"dhcp": False, "address": ui.ask("Adresse mit Präfix (z. B. 192.168.10.5/24):"),
                          "gateway": ui.ask("Gateway:"),
                          "dns": ui.ask("DNS-Server (Leerzeichen getrennt):", "9.9.9.9").split()}
    cfg["users"] = [_ask_user(ui, hasher or hash_password, fetch or fetch_keys)]

    used = [n for pool in cfg["pools"] for n in pool["disks"] if disks[n].in_use]
    if used:
        listing = "\n".join(f"  {n}: {'; '.join(disks[n].in_use)}" for n in used)
        answer = ui.ask(f"Diese Platten sind belegt und werden GELÖSCHT:\n{listing}\n\n"
                        f"Zum Bestätigen {CONFIRM} eintippen:")
        if answer.strip() != CONFIRM:
            raise Cancelled()
        cfg["wipe"] = True
    return cfg


def summary(cfg, disks):
    """Prüfung und Plan als Text für die Abschlussanzeige; (ok, Text)."""
    checked, findings = config_mod.check(cfg, disks)
    lines = [str(f) for f in findings]
    ok = not any(f.level == config_mod.ERROR for f in findings)
    if ok:
        lines += [f"* {s.text}" for s in plan.build(checked, disks) if s.text]
    return ok, "\n".join(lines)


def save(cfg, path):
    with open(path, "w") as f:
        f.write("# Erzeugt von bashclub-install wizard; mit validate/plan/install nutzbar\n")
        yaml.safe_dump(cfg, f, allow_unicode=True, sort_keys=False)
