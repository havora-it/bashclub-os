"""Interaktiver Assistent: erzeugt dieselbe YAML-Datei wie für die
unbeaufsichtigte Installation (ein Weg, jede Installation wiederholbar).

Die Oberfläche ist austauschbar: WhiptailUI im Betrieb, in Tests eine
Attrappe mit vorgegebenen Antworten.
"""

import subprocess

import yaml

from bashclub_install import config as config_mod, plan
from bashclub_install.disks import human

TITLE = "Debian bashclub Edition"
BOOT_LAYOUTS = {"single": "eine Platte", "mirror": "Spiegel über alle Platten",
                "raid10": "gestreifte 2er-Spiegel"}
DATA_LAYOUTS = {**BOOT_LAYOUTS, "raidz1": "RAIDZ1 (eine Platte darf ausfallen)",
                "raidz2": "RAIDZ2 (zwei Platten dürfen ausfallen)",
                "raidz3": "RAIDZ3 (drei Platten dürfen ausfallen)"}


class Cancelled(Exception):
    pass


class WhiptailUI:
    """Dialoge mit whiptail; Abbrechen wirft Cancelled."""

    def _run(self, args):
        result = subprocess.run(["whiptail", "--title", TITLE, *args], stderr=subprocess.PIPE, text=True)
        if result.returncode != 0:
            raise Cancelled()
        return result.stderr.strip()

    def message(self, text):
        self._run(["--scrolltext", "--msgbox", text, "24", "100"])

    def ask(self, text, default=""):
        return self._run(["--inputbox", text, "10", "100", default])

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


def run(ui, disks):
    """Fragt alles ab und gibt die Konfiguration (dict) zurück."""
    available = {n: d for n, d in physical_disks(disks).items() if not d.mounted}
    if not available:
        raise config_mod.ConfigError("keine freie Platte gefunden")
    cfg = {"version": 1, "hostname": ui.ask("Hostname:", "debian"), "pools": []}

    chosen, layout = _pick_pool(ui, available, BOOT_LAYOUTS,
                                "Boot-Pool (System): Platten wählen. Jede bekommt eine EFI-Partition.")
    cfg["pools"].append({"name": "rpool", "boot": True, "layout": layout, "disks": chosen})
    for name in chosen:
        del available[name]

    while available and ui.yesno("Weiteren Datenpool aus den übrigen Platten anlegen?"):
        name = ui.ask("Name des Pools:", "tank" if len(cfg["pools"]) == 1 else f"daten{len(cfg['pools'])}")
        chosen, layout = _pick_pool(ui, available, DATA_LAYOUTS, f"Platten für Pool {name}:")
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
    cfg["ssh_authorized_keys"] = [ui.ask("SSH-Schlüssel für root (Anmeldung nur mit Schlüssel):")]

    used = [n for pool in cfg["pools"] for n in pool["disks"] if disks[n].in_use]
    if used:
        listing = "\n".join(f"  {n}: {'; '.join(disks[n].in_use)}" for n in used)
        if not ui.yesno(f"Diese Platten sind belegt und werden GELÖSCHT:\n{listing}\n\nFortfahren?"):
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
