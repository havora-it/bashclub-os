"""Kommandozeile bashclub-install."""

import argparse
import shlex
import sys
from pathlib import Path

from bashclub_install import __version__, config, console, disks as disks_mod, install, plan, product, recovery, regions, \
    secureboot, wizard
from bashclub_install import i18n
from bashclub_install.i18n import _

OK, INVALID, USAGE = 0, 1, 2
SHELL = 10      # tui: Nutzer möchte eine Shell
REBOOT = 11     # tui: neu starten (MOK-Schlüssel vorgemerkt)


def parser():
    p = argparse.ArgumentParser(prog="bashclub-install",
                                description=f"{product.NAME} auf ZFS installieren.")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="command", required=True, metavar="BEFEHL")
    sub.add_parser("disks", help="Platten auflisten (by-id, Größe, Modell, Belegung)")
    v = sub.add_parser("validate", help="Konfiguration prüfen")
    v.add_argument("config")
    d = sub.add_parser("plan", help="Trockenlauf: was mit welcher Platte passiert, mit Befehlen")
    d.add_argument("config")
    w = sub.add_parser("wizard", help="interaktiv: erzeugt die Konfigurationsdatei (Platten, Pools, Netz, Zugang)")
    w.add_argument("--output", default="install.yaml", help="Ziel der YAML-Datei (Standard: install.yaml)")
    sub.add_parser("mok", help="bashclub-Schlüssel für Secure Boot vormerken (Rückgabe 11: neu starten)")
    t = sub.add_parser("tui", help="Installer der ISO: Assistent, Bestätigung, Installation (Rückgabe 0: neu starten)")
    t.add_argument("--packages", required=True)
    t.add_argument("--log", default="/var/log/bashclub-install.log")
    t.add_argument("--output", default="/run/bashclub-install/install.yaml")
    sub.add_parser("font", help="setfont-Argumente für die Konsole passend zur Auflösung (Live-System)")
    r = sub.add_parser("recovery", help="Wiederherstellung: Menü bzw. Befehle (bashclub-recovery --help)")
    r.add_argument("args", nargs=argparse.REMAINDER)
    i = sub.add_parser("install", help="installieren (löscht die Platten des Plans)")
    i.add_argument("config")
    i.add_argument("--packages", required=True, help="Verzeichnis mit unseren Paketen (Kernel, OpenZFS, bashclub-zfsbootmenu, bashclub-base …)")
    i.add_argument("--log", default="/var/log/bashclub-install.log")
    return p


def boot_language(cmdline_path="/proc/cmdline"):
    """Sprache aus dem Bootmenü (locales=fr_FR.UTF-8 → fr), sonst Deutsch."""
    try:
        words = Path(cmdline_path).read_text().split()
    except OSError:
        return "de"
    for word in words:
        if word.startswith("locales="):
            language = word.split("=", 1)[1][:2]
            if language in regions.LANGUAGES:
                return language
    return "de"


def tui(args, discover, ui, runner_factory=install.Runner, language=None, sb_check=secureboot.check):
    """Secure Boot prüfen, dann Assistent (mit Zusammenfassung und
    Bestätigung) → Installation, bis es klappt oder der Nutzer eine Shell
    möchte. Esc bei einer Ja/Nein-Frage hier gilt als Nein."""
    language = language or boot_language()
    i18n.set_language(language)
    try:
        sb = sb_check(ui)
    except wizard.Back:
        sb = secureboot.SHELL
    if sb == secureboot.REBOOT:
        return REBOOT
    if sb == secureboot.SHELL:
        return SHELL
    state = {}                       # Eingaben bleiben über Neustarts des Assistenten erhalten
    while True:
        found = discover()
        try:
            cfg = wizard.run(ui, found, language=language, state=state, confirm=True,
                             kernel_lines=install.kernel_lines(args.packages), boot_line=config.boot_kernel_line())
        except (wizard.Cancelled, config.ConfigError) as e:
            text = _("Assistent abgebrochen.") + (f"\n\n{e}" if str(e) else "")
            if _yes(ui, text + "\n\n" + _("Zurück in den Assistenten? (Nein: Shell, zurück mit exit)")):
                continue
            return SHELL
        language = cfg["language"]
        Path(args.output).parent.mkdir(parents=True, exist_ok=True)
        wizard.save(cfg, args.output)
        checked, _findings = config.check(cfg, found)
        print("\033[2J\033[H", end="", flush=True)
        try:
            install.install(checked, found, args.packages, runner_factory(args.log),
                            out=lambda line: print(f"* {line}", flush=True))
        except install.InstallError as e:
            ui.message(_("Installation fehlgeschlagen:") + f"\n\n{e}\n\n" + _tail(args.log))
            if _yes(ui, _("Shell öffnen? (Nein: Assistent erneut)")):
                return SHELL
            continue
        ui.message(_("Installation abgeschlossen.") + "\n\n"
                   + _("Installationsmedium entfernen; mit OK wird neu gestartet."))
        return OK


def _yes(ui, text):
    try:
        return ui.yesno(text)
    except wizard.Back:
        return False


def _tail(log, lines=20):
    try:
        return "\n".join(Path(log).read_text().splitlines()[-lines:])
    except OSError:
        return ""


def main(argv=None, discover=disks_mod.discover, ui=None):
    args = parser().parse_args(argv)
    if args.command == "recovery":
        language = boot_language()
        i18n.set_language(language)
        return recovery.main(args.args, ui=ui, language=language)
    if args.command == "tui":
        return tui(args, discover, ui or wizard.WhiptailUI())
    if args.command == "mok":
        i18n.set_language(boot_language())
        state = secureboot.import_key(ui or wizard.WhiptailUI())
        return {secureboot.REBOOT: REBOOT, secureboot.SHELL: SHELL}.get(state, OK)
    if args.command == "font":
        print(" ".join(console.setfont_args()))
        return OK
    found = discover()
    if args.command == "wizard":
        ui = ui or wizard.WhiptailUI()
        try:
            cfg = wizard.run(ui, found)
        except wizard.Cancelled:
            print("Abgebrochen, nichts gespeichert.", file=sys.stderr)
            return USAGE
        wizard.save(cfg, args.output)
        ok, text = wizard.summary(cfg, found)
        ui.message(f"Gespeichert: {args.output}\n\n{text}\n\n"
                   + (f"Installieren mit: bashclub-install install {args.output} …" if ok
                      else "Die Konfiguration hat Fehler (siehe oben)."))
        print(f"Gespeichert: {args.output}")
        return OK if ok else INVALID
    if args.command == "disks":
        for name, disk in found.items():
            state = "; ".join(disk.in_use) or "leer"
            if disk.mounted:
                state += "; IN BENUTZUNG: " + ", ".join(disk.mounted)
            print(f"{name}  {disks_mod.human(disk.size):>9}  {'HDD' if disk.rotational else 'SSD'}  "
                  f"{disk.model}  [{state}]")
        return OK
    try:
        data = config.load(args.config)
    except config.ConfigError as e:
        print(f"FEHLER {e}", file=sys.stderr)
        return INVALID
    cfg, findings = config.check(data, found)
    for finding in findings:
        print(finding, file=sys.stderr)
    if any(f.level == config.ERROR for f in findings):
        return INVALID
    if args.command == "validate":
        print(f"OK {args.config}")
        return OK
    if args.command == "install":
        try:
            install.install(cfg, found, args.packages, install.Runner(args.log),
                            out=lambda text: print(f"* {text}", flush=True))
        except install.InstallError as e:
            print(f"FEHLER {e}", file=sys.stderr)
            return INVALID
        return OK
    print("Trockenlauf, nichts wird geändert:")
    for step in plan.build(cfg, found):
        if step.text:
            print(f"* {step.text}")
        if step.argv:
            print(f"    {shlex.join(step.argv)}")
    return OK
