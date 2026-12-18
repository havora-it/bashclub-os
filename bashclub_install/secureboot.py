"""Secure Boot und bashclub-Schlüssel (MOK). Seit 2026-10-24 (Thorsten):
Unter UEFI mit shim wird der Schlüssel eingeschrieben, auch wenn Secure
Boot gerade aus oder im Setup Mode ist. Wird Secure Boot später eingeschaltet
(z. B. BIOS auf Werkseinstellungen), startet das System sonst nicht mehr:
ZFSBootMenu und das ZFS-Modul sind mit diesem Schlüssel signiert.
Einschreiben: mokutil --import, Neustart, Bestätigung im MokManager.
Bei Secure Boot aus nur angeboten (bashclub-os#48): Manche Firmware (netcup-VPS)
hat gar kein Secure Boot, der MokManager startet dort nicht. „Ohne Schlüssel
weiter“ oder ein Fehlschlag beim Vormerken führt dann zur Installation; der
Schlüssel lässt sich später mit sudo bashclub-mok-enroll einschreiben (die motd
erinnert daran). Bei Secure Boot an bleibt er Pflicht: ohne ihn lädt ZFS nicht.
Unbeaufsichtigt (Antwortdatei, ohne Assistent) seit 2026-12-19 nur bei Secure
Boot an vorgemerkt, sonst Hinweis auf bashclub-mok-enroll (unattended()).
"""

import subprocess
from pathlib import Path

from bashclub_install.i18n import _

# MOK-Zertifikat des Modulschlüssels (DER), legt der ISO-Build ab
MOK_CERT = Path(__file__).resolve().parent.parent / "mok.der"
# Einmal-Passwort für MokManager; schützt nur die Bestätigung an der Konsole
MOK_PASSWORD = "bashclub"
READY, REBOOT, SHELL = "ready", "reboot", "shell"
# Ergebnis von unattended()
OFF, QUEUED, FAILED = "off", "queued", "failed"
EFI = Path("/sys/firmware/efi")
# Im Assistenten abgelehnt (Secure Boot aus): die Installation merkt dann nicht
# erneut vor, sonst startete der erste Neustart doch in den MokManager
skipped = False
# Legt shim beim Start an (Spiegel der MOK-Liste); fehlt sie, ist kein shim im
# Startweg und der MokManager nicht erreichbar
MOKLIST = EFI / "efivars" / "MokListRT-605dab50-e046-4300-abb6-3dd810dd8b23"


def _out(argv, run):
    result = run(argv, capture_output=True, text=True)
    return result.returncode, result.stdout


def enrolled(run, cert):
    return "is already enrolled" in _out(["mokutil", "--test-key", str(cert)], run)[1]


def queue(run, cert):
    """Schlüssel vormerken (nächster Start: MokManager). Fehlertext oder ""."""
    result = run(["mokutil", "--import", str(cert)], input=f"{MOK_PASSWORD}\n{MOK_PASSWORD}\n",
                 capture_output=True, text=True)
    return "" if result.returncode == 0 else (result.stderr or result.stdout or "mokutil").strip()


def steps():
    return ("  Enroll MOK → Continue → Yes → " + _("Passwort {password}").format(password=MOK_PASSWORD)
            + " → Reboot")


def check(ui, run=subprocess.run, cert=MOK_CERT, efi=EFI, moklist=MOKLIST):
    """Vor dem Assistenten. READY: weiter; REBOOT: Schlüssel vorgemerkt,
    Neustart in den MokManager; SHELL: Nutzer löst es selbst."""
    global skipped
    loads = _out(["modprobe", "zfs"], run)[0] == 0
    def module_problem():
        ui.message(_("Das ZFS-Modul lädt nicht. Details mit dmesg in der Shell."))
        return SHELL
    if not efi.is_dir() or not cert.is_file():       # BIOS: kein Secure Boot
        return READY if loads else module_problem()
    if enrolled(run, cert):
        return READY if loads else module_problem()
    if not moklist.exists():
        if not loads:
            return module_problem()
        ui.message(_("Ohne shim gestartet: Der bashclub-Schlüssel lässt sich jetzt nicht einschreiben. "
                     "Wird Secure Boot später eingeschaltet, im installierten System zuerst "
                     "sudo bashclub-mok-enroll ausführen."))
        return READY
    secure = secure_boot(run)
    later = _("Später im installierten System: sudo bashclub-mok-enroll")
    if secure:
        text = (_("Secure Boot ist eingeschaltet, der bashclub-Schlüssel aber noch nicht eingeschrieben. "
                  "Ohne ihn lädt das ZFS-Modul nicht.")
                + "\n\n" + _("Jetzt einschreiben? Der Rechner startet dann neu in den blauen MokManager:") + "\n"
                + steps() + "\n\n" + _("Nein: Shell, ohne Installation."))
        if not ui.yesno(text):
            return SHELL
    else:
        text = (_("Secure Boot ist aus oder im Setup Mode. Empfohlen: den bashclub-Schlüssel trotzdem "
                  "einschreiben. Wird Secure Boot später eingeschaltet (z. B. BIOS auf Werkseinstellungen), "
                  "startet das System sonst nicht mehr.")
                + "\n\n" + _("Jetzt einschreiben? Der Rechner startet dann neu in den blauen MokManager:") + "\n"
                + steps() + "\n\n" + _("Hat die Firmware kein Secure Boot (manche VPS), ohne Schlüssel weiter.")
                + "\n" + later)
        if not ui.yesno(text, yes=_("Einschreiben"), no=_("Ohne Schlüssel weiter")):
            if not loads:
                return module_problem()
            # Ein Vormerken aus einem früheren Versuch zurücknehmen (der
            # MokManager kam auf dieser Firmware vielleicht nie zum Zug)
            run(["mokutil", "--revoke-import"], capture_output=True, text=True)
            skipped = True
            ui.message(_("Ohne bashclub-Schlüssel weiter.") + "\n\n" + later)
            return READY
    error = queue(run, cert)
    if not error:
        return REBOOT
    if secure:
        ui.message(_("Vormerken fehlgeschlagen:") + f"\n\n{error}")
        return SHELL
    # Secure Boot aus: Installation geht auch ohne Schlüssel
    ui.message(_("Vormerken fehlgeschlagen:") + f"\n\n{error}\n\n" + _("Weiter ohne Schlüssel.") + "\n" + later)
    if not loads:
        return module_problem()
    skipped = True
    return READY


def secure_boot(run):
    return "SecureBoot enabled" in _out(["mokutil", "--sb-state"], run)[1]


def unattended(run=subprocess.run, cert=MOK_CERT, efi=EFI, moklist=MOKLIST):
    """Unbeaufsichtigte Installation (ohne Assistent): Schlüssel nur bei Secure
    Boot an vormerken, dort Pflicht (Entscheidung Thorsten 2026-12-19). Bei
    Secure Boot aus nicht: Firmware ohne Secure Boot (netcup-VPS) startete
    sonst beim ersten Start den MokManager, und niemand sitzt davor.
    (Zustand, Text fürs Protokoll): OFF (nicht vorgemerkt, Hinweis auch am
    Ende), QUEUED, FAILED; (None, None) bei BIOS, ohne shim, schon
    eingeschrieben bzw. im Assistenten abgelehnt."""
    if skipped or not efi.is_dir() or not moklist.exists() or not cert.is_file() or enrolled(run, cert):
        return None, None
    if not secure_boot(run):
        return OFF, _("Secure Boot aus – MOK nicht eingeschrieben; später mit sudo bashclub-mok-enroll")
    error = queue(run, cert)
    if error:
        return FAILED, _("Vormerken fehlgeschlagen:") + f" {error}"
    return QUEUED, _("bashclub-Schlüssel vorgemerkt: beim ersten Start im MokManager bestätigen")


def import_key(ui, run=subprocess.run, cert=MOK_CERT, efi=EFI, moklist=MOKLIST):
    """Menüeintrag „bashclub-Schlüssel einschreiben“: ohne Rückfrage vormerken
    und neu starten; shim startet dann den MokManager selbst. Aus GRUB per
    chainloader gestartet, zeichnete MokManager im Grafikmodus von GRUB nur
    einen kaputten Bildschirm (gesehen 2026-10-24). Auch bei ausgeschaltetem
    Secure Boot (für später). READY, REBOOT oder SHELL."""
    if not efi.is_dir() or not moklist.exists():
        ui.message(_("Ohne UEFI und shim lässt sich der bashclub-Schlüssel nicht einschreiben."))
        return READY
    if not cert.is_file():
        ui.message(_("Diese ISO enthält keinen Schlüssel zum Einschreiben."))
        return SHELL
    if enrolled(run, cert):
        ui.message(_("Der bashclub-Schlüssel ist bereits eingeschrieben."))
        return READY
    error = queue(run, cert)
    if error:
        ui.message(_("Vormerken fehlgeschlagen:") + f"\n\n{error}")
        return SHELL
    ui.message(_("Der bashclub-Schlüssel ist vorgemerkt. Mit OK startet der Rechner neu in den blauen MokManager:")
               + "\n" + steps())
    return REBOOT
