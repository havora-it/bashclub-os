"""Kommandozeile bashclub-install."""

import argparse
import shlex
import sys

from bashclub_install import __version__, config, disks as disks_mod, install, plan, wizard

OK, INVALID, USAGE = 0, 1, 2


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
    i = sub.add_parser("install", help="installieren (löscht die Platten des Plans)")
    i.add_argument("config")
    i.add_argument("--packages", required=True, help="Verzeichnis mit bashclub-zfs-kernel und OpenZFS-Paketen")
    i.add_argument("--zbm", required=True, help="Verzeichnis mit zfsbootmenu.EFI, vmlinuz-bootmenu, initramfs-bootmenu.img")
    i.add_argument("--log", default="/var/log/bashclub-install.log")
    return p


def main(argv=None, discover=disks_mod.discover, ui=None):
    args = parser().parse_args(argv)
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
