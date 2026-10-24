"""Kommandozeile bashclub-install."""

import argparse
import shlex
import sys
from pathlib import Path

from bashclub_install import __version__, config, disks as disks_mod, install, plan, regions, secureboot, wizard
from bashclub_install import i18n
from bashclub_install.i18n import _

OK, INVALID, USAGE = 0, 1, 2
SHELL = 10      # tui: Nutzer möchte eine Shell
REBOOT = 11     # tui: neu starten (MOK-Schlüssel vorgemerkt)


def parser():
    p = argparse.ArgumentParser(prog="bashclub-install",
                                description="Debian bashclub Edition auf ZFS installieren.")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="command", required=True, metavar="BEFEHL")
    sub.add_parser("disks", help="Platten auflisten (by-id, Größe, Modell, Belegung)")
    v = sub.add_parser("validate", help="Konfiguration prüfen")
    v.add_argument("config")
    d = sub.add_parser("plan", help="Trockenlauf: was mit welcher Platte passiert, mit Befehlen")
    d.add_argument("config")
    w = sub.add_parser("wizard", help="interaktiv: erzeugt die Konfigurationsdatei (Platten, Pools, Netz, Zugang)")
    w.add_argument("--output", default="install.yaml", help="Ziel der YAML-Datei (Standard: install.yaml)")
    t = sub.add_parser("tui", help="Installer der ISO: Assistent, Bestätigung, Installation (Rückgabe 0: neu starten)")
    t.add_argument("--packages", required=True)
    t.add_argument("--zbm", required=True)
    t.add_argument("--log", default="/var/log/bashclub-install.log")
    t.add_argument("--output", default="/run/bashclub-install/install.yaml")
    i = sub.add_parser("install", help="installieren (löscht die Platten des Plans)")
    i.add_argument("config")
    i.add_argument("--packages", required=True, help="Verzeichnis mit bashclub-zfs-kernel und OpenZFS-Paketen")
    i.add_argument("--zbm", required=True, help="Verzeichnis mit zfsbootmenu.EFI, vmlinuz-bootmenu, initramfs-bootmenu.img")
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
    """Secure Boot prüfen, dann Assistent → Zusammenfassung → Bestätigung →
    Installation, bis es klappt oder der Nutzer eine Shell möchte."""
    language = language or boot_language()
    i18n.set_language(language)
    state = sb_check(ui)
    if state == secureboot.REBOOT:
        return REBOOT
    if state == secureboot.SHELL:
        return SHELL
    while True:
        found = discover()
        try:
            cfg = wizard.run(ui, found, language=language)
        except (wizard.Cancelled, config.ConfigError) as e:
            text = _("Assistent abgebrochen.") + (f"\n\n{e}" if str(e) else "")
            if ui.yesno(text + "\n\n" + _("Neu beginnen? (Nein: Shell, zurück mit exit)")):
                continue
            return SHELL
        language = cfg["language"]
        ok, text = wizard.summary(cfg, found)
        if not ok:
            ui.message(_("Die Konfiguration hat Fehler:") + f"\n\n{text}")
            continue
        ui.message(_("Zusammenfassung") + f"\n\n{text}")
        if not ui.yesno(_("Jetzt installieren?") + "\n\n" + _("Die gewählten Platten werden GELÖSCHT."),
                        default_no=True):
            continue
        Path(args.output).parent.mkdir(parents=True, exist_ok=True)
        wizard.save(cfg, args.output)
        checked, _findings = config.check(cfg, found)
        print("\033[2J\033[H", end="", flush=True)
        try:
            install.install(checked, found, args.packages, args.zbm, runner_factory(args.log),
                            out=lambda line: print(f"* {line}", flush=True))
        except install.InstallError as e:
            ui.message(_("Installation fehlgeschlagen:") + f"\n\n{e}\n\n" + _tail(args.log))
            if ui.yesno(_("Shell öffnen? (Nein: Assistent erneut)")):
                return SHELL
            continue
        ui.message(_("Installation abgeschlossen.") + "\n\n"
                   + _("Installationsmedium entfernen; mit OK wird neu gestartet."))
        return OK


def _tail(log, lines=20):
    try:
        return "\n".join(Path(log).read_text().splitlines()[-lines:])
    except OSError:
        return ""


def main(argv=None, discover=disks_mod.discover, ui=None):
    args = parser().parse_args(argv)
    if args.command == "tui":
        return tui(args, discover, ui or wizard.WhiptailUI())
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
            install.install(cfg, found, args.packages, args.zbm, install.Runner(args.log),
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
