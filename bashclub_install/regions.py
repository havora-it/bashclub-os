"""Sprachen, Länder, Zeitzonen und Tastaturen für den Assistenten.

Die Namen von Ländern und Tastaturen übersetzt Debian (iso-codes,
xkb-data); hier stehen nur die Zuordnungen. Fehlen die Übersetzungen,
erscheinen die englischen Namen.
"""

import gettext
from pathlib import Path

# Sprache des Assistenten → (Name in der Sprache selbst, Locale-Vorgabe)
LANGUAGES = {
    "de": ("Deutsch", "de_DE.UTF-8"),
    "en": ("English", "en_US.UTF-8"),
    "fr": ("Français", "fr_FR.UTF-8"),
    "it": ("Italiano", "it_IT.UTF-8"),
    "es": ("Español", "es_ES.UTF-8"),
    "nl": ("Nederlands", "nl_NL.UTF-8"),
    "pl": ("Polski", "pl_PL.UTF-8"),
}

# EU-27, EFTA und Vereinigtes Königreich: (englischer Name aus iso-codes,
# Zeitzonen – die erste ist der Vorschlag, Tastatur als XKB-Layout(Variante))
COUNTRIES = {
    "AT": ("Austria", ["Europe/Vienna"], "at"),
    "BE": ("Belgium", ["Europe/Brussels"], "be"),
    "BG": ("Bulgaria", ["Europe/Sofia"], "bg"),
    "HR": ("Croatia", ["Europe/Zagreb"], "hr"),
    "CY": ("Cyprus", ["Asia/Nicosia", "Asia/Famagusta"], "gr"),
    "CZ": ("Czechia", ["Europe/Prague"], "cz"),
    "DK": ("Denmark", ["Europe/Copenhagen"], "dk"),
    "EE": ("Estonia", ["Europe/Tallinn"], "ee"),
    "FI": ("Finland", ["Europe/Helsinki"], "fi"),
    "FR": ("France", ["Europe/Paris"], "fr"),
    "DE": ("Germany", ["Europe/Berlin"], "de"),
    "GR": ("Greece", ["Europe/Athens"], "gr"),
    "HU": ("Hungary", ["Europe/Budapest"], "hu"),
    "IS": ("Iceland", ["Atlantic/Reykjavik"], "is"),
    "IE": ("Ireland", ["Europe/Dublin"], "ie"),
    "IT": ("Italy", ["Europe/Rome"], "it"),
    "LV": ("Latvia", ["Europe/Riga"], "lv"),
    "LI": ("Liechtenstein", ["Europe/Vaduz"], "ch"),
    "LT": ("Lithuania", ["Europe/Vilnius"], "lt"),
    "LU": ("Luxembourg", ["Europe/Luxembourg"], "ch(fr)"),
    "MT": ("Malta", ["Europe/Malta"], "mt"),
    "NL": ("Netherlands", ["Europe/Amsterdam"], "us"),
    "NO": ("Norway", ["Europe/Oslo"], "no"),
    "PL": ("Poland", ["Europe/Warsaw"], "pl"),
    "PT": ("Portugal", ["Europe/Lisbon", "Atlantic/Madeira", "Atlantic/Azores"], "pt"),
    "RO": ("Romania", ["Europe/Bucharest"], "ro"),
    "SK": ("Slovakia", ["Europe/Bratislava"], "sk"),
    "SI": ("Slovenia", ["Europe/Ljubljana"], "si"),
    "ES": ("Spain", ["Europe/Madrid", "Atlantic/Canary", "Africa/Ceuta"], "es"),
    "SE": ("Sweden", ["Europe/Stockholm"], "se"),
    "CH": ("Switzerland", ["Europe/Zurich"], "ch"),
    "GB": ("United Kingdom", ["Europe/London"], "gb"),
}

# Vorschlag für das Land je Sprache
LANGUAGE_COUNTRY = {"de": "DE", "en": "GB", "fr": "FR", "it": "IT", "es": "ES", "nl": "NL", "pl": "PL"}

# Tastaturen zur Auswahl: alle Länderlayouts, dazu gängige Ergänzungen
# (englischer Name wie in xkb-data, base.lst)
KEYBOARDS = {
    "de": "German", "de(nodeadkeys)": "German (no dead keys)", "at": "German (Austria)",
    "ch": "German (Switzerland)", "ch(fr)": "French (Switzerland)", "fr": "French",
    "be": "Belgian", "gb": "English (UK)", "us": "English (US)", "us(intl)": "English (US, intl., with dead keys)",
    "ie": "Irish", "it": "Italian", "es": "Spanish", "pt": "Portuguese", "nl": "Dutch",
    "pl": "Polish", "cz": "Czech", "sk": "Slovak", "si": "Slovenian", "hr": "Croatian",
    "hu": "Hungarian", "ro": "Romanian", "bg": "Bulgarian", "gr": "Greek", "dk": "Danish",
    "se": "Swedish", "fi": "Finnish", "no": "Norwegian", "is": "Icelandic", "ee": "Estonian",
    "lv": "Latvian", "lt": "Lithuanian", "mt": "Maltese",
}

LOCALE_DIR = "/usr/share/locale"
SUPPORTED = Path("/usr/share/i18n/SUPPORTED")


def _translator(domain, language):
    return gettext.translation(domain, LOCALE_DIR, languages=[language], fallback=True)


def country_name(code, language):
    return _translator("iso_3166-1", language).gettext(COUNTRIES[code][0])


def keyboard_name(layout, language):
    return _translator("xkeyboard-config", language).gettext(KEYBOARDS.get(layout, layout))


def split_keyboard(layout):
    """„ch(fr)“ → („ch“, „fr“); „de“ → („de“, „“)"""
    if "(" in layout:
        base, variant = layout.rstrip(")").split("(", 1)
        return base, variant
    return layout, ""


def locale_for(language, country, supported=None):
    """sprache_LAND.UTF-8, sofern Debian es kennt, sonst die Vorgabe der Sprache."""
    if supported is None:
        try:
            supported = {line.split()[0] for line in SUPPORTED.read_text().splitlines() if line.strip()}
        except OSError:
            supported = set()
    candidate = f"{language}_{country}.UTF-8"
    return candidate if candidate in supported else LANGUAGES[language][1]


def european_timezones(zoneinfo=Path("/usr/share/zoneinfo")):
    """Alle Zeitzonen der Länderliste und Europe/*, sortiert, dazu UTC."""
    zones = {zone for _, country_zones, _ in COUNTRIES.values() for zone in country_zones}
    europe = zoneinfo / "Europe"
    if europe.is_dir():
        zones |= {f"Europe/{p.name}" for p in europe.iterdir() if p.is_file()}
    return sorted(zones) + ["Etc/UTC"]
