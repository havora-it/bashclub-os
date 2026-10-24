"""Uhrzeit per NTP stellen und in die Hardware-Uhr (RTC) schreiben. Mit
falscher Uhr (z. B. leere CMOS-Batterie) lehnt apt Signaturen als ungültig ab
(Signatur „aus der Zukunft“, Schlüssel „noch nicht gültig“); gesehen auf einem
alten Laptop 2026-10-24."""

import subprocess
import time

from bashclub_install.i18n import _


def warning():
    return _("Uhrzeit nicht per NTP gestellt, gilt: {now}. Weicht sie stark ab, scheitern Signaturprüfungen.").format(
        now=time.strftime("%Y-%m-%d %H:%M"))


def sync(out=None, run=subprocess.run, sleep=time.sleep, seconds=60):
    """True, wenn die Uhr per NTP gestellt ist; dann auch die RTC (UTC).
    Sonst Warnung über out und False."""
    run(["timedatectl", "set-ntp", "true"], capture_output=True)
    for _attempt in range(seconds):
        result = run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"], capture_output=True, text=True)
        if result.stdout.strip() == "yes":
            run(["hwclock", "--systohc", "--utc"], capture_output=True)
            return True
        sleep(1)
    if out:
        out(warning())
    return False
