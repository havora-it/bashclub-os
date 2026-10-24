"""Secure Boot im Live-System: Ist es an und der bashclub-Schlüssel nicht
eingeschrieben, lädt unser ZFS-Modul nicht. Der Installer bietet dann an,
den Schlüssel per MokManager einzuschreiben (ein Neustart mit Bestätigung
an der Konsole, wie bei DKMS-Modulen unter Debian).
"""

import subprocess
from pathlib import Path

from bashclub_install.i18n import _

# MOK-Zertifikat des Modulschlüssels (DER), legt der ISO-Build ab
MOK_CERT = Path(__file__).resolve().parent.parent / "mok.der"
# Einmal-Passwort für MokManager; schützt nur die Bestätigung an der Konsole
MOK_PASSWORD = "bashclub"
READY, REBOOT, SHELL = "ready", "reboot", "shell"


def _out(argv, run):
    result = run(argv, capture_output=True, text=True)
    return result.returncode, result.stdout


def check(ui, run=subprocess.run, cert=MOK_CERT):
    """READY, wenn das ZFS-Modul lädt; sonst Rückfrage. REBOOT nach dem
    Vormerken des Schlüssels, SHELL, wenn der Nutzer es selbst lösen will."""
    if _out(["modprobe", "zfs"], run)[0] == 0:
        return READY
    _rc, state = _out(["mokutil", "--sb-state"], run)
    if "SecureBoot enabled" not in state:
        ui.message(_("Das ZFS-Modul lädt nicht, obwohl Secure Boot aus ist. Details mit dmesg in der Shell."))
        return SHELL
    if not cert.is_file():
        ui.message(_("Secure Boot ist eingeschaltet, und diese ISO enthält keinen Schlüssel zum Einschreiben. "
                     "Bitte Secure Boot im Firmware-Setup ausschalten."))
        return SHELL
    _rc, enrolled = _out(["mokutil", "--test-key", str(cert)], run)
    if "is already enrolled" in enrolled:
        ui.message(_("Der bashclub-Schlüssel ist eingeschrieben, das ZFS-Modul lädt trotzdem nicht. "
                     "Details mit dmesg in der Shell."))
        return SHELL
    text = (_("Secure Boot ist eingeschaltet, der bashclub-Schlüssel aber noch nicht eingeschrieben. "
              "Ohne ihn lädt das ZFS-Modul nicht.") + "\n\n"
            + _("Jetzt einschreiben? Der Rechner startet dann neu in den blauen MokManager:") + "\n"
            + "  Enroll MOK → Continue → Yes → " + _("Passwort {password}").format(password=MOK_PASSWORD)
            + " → Reboot\n\n"
            + _("Nein: Secure Boot im Firmware-Setup ausschalten (Shell)."))
    if not ui.yesno(text):
        return SHELL
    result = run(["mokutil", "--import", str(cert)], input=f"{MOK_PASSWORD}\n{MOK_PASSWORD}\n",
                 capture_output=True, text=True)
    if result.returncode != 0:
        ui.message(_("Vormerken fehlgeschlagen:") + f"\n\n{result.stderr}")
        return SHELL
    return REBOOT


def import_key(ui, run=subprocess.run, cert=MOK_CERT):
    """Menüeintrag „bashclub-Schlüssel einschreiben“: ohne Rückfrage vormerken
    und neu starten; shim startet dann den MokManager selbst. Aus GRUB per
    chainloader gestartet, zeichnete MokManager im Grafikmodus von GRUB nur
    einen kaputten Bildschirm (gesehen 2026-10-24). READY, REBOOT oder SHELL."""
    _rc, state = _out(["mokutil", "--sb-state"], run)
    if "SecureBoot enabled" not in state:
        ui.message(_("Secure Boot ist aus; der bashclub-Schlüssel wird nicht gebraucht."))
        return READY
    if not cert.is_file():
        ui.message(_("Diese ISO enthält keinen Schlüssel zum Einschreiben."))
        return SHELL
    _rc, enrolled = _out(["mokutil", "--test-key", str(cert)], run)
    if "is already enrolled" in enrolled:
        ui.message(_("Der bashclub-Schlüssel ist bereits eingeschrieben."))
        return READY
    result = run(["mokutil", "--import", str(cert)], input=f"{MOK_PASSWORD}\n{MOK_PASSWORD}\n",
                 capture_output=True, text=True)
    if result.returncode != 0:
        ui.message(_("Vormerken fehlgeschlagen:") + f"\n\n{result.stderr}")
        return SHELL
    ui.message(_("Der bashclub-Schlüssel ist vorgemerkt. Mit OK startet der Rechner neu in den blauen MokManager:")
               + "\n  Enroll MOK → Continue → Yes → " + _("Passwort {password}").format(password=MOK_PASSWORD)
               + " → Reboot")
    return REBOOT
