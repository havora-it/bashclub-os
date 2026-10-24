"""Übersetzung der Texte des Installers (gettext, Domäne bashclub-install).

Ausgangssprache ist Deutsch; die Übersetzungen liegen als po/<sprache>.po im
Repo, der Build übersetzt sie nach bashclub_install/locale/ (msgfmt). Fehlt
eine Übersetzung, erscheint der deutsche Text.
"""

import gettext
from pathlib import Path

DOMAIN = "bashclub-install"
LOCALE_DIR = Path(__file__).resolve().parent / "locale"

_translation = gettext.NullTranslations()
_language = "de"


def set_language(language):
    global _translation, _language
    _language = language
    _translation = gettext.translation(DOMAIN, LOCALE_DIR, languages=[language], fallback=True)


def language():
    return _language


def _(text):
    return _translation.gettext(text)
