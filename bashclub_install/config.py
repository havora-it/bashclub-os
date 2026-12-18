"""Konfiguration lesen, gegen das Schema prüfen, Standardwerte setzen, quer prüfen."""

import copy
import json
from dataclasses import dataclass
from pathlib import Path

import jsonschema
import yaml

from bashclub_install import network as net_mod, regions
from bashclub_install.disks import BY_ID, KERNEL, canonical, human

SCHEMA = Path(__file__).resolve().parent.parent / "schema" / "install.schema.json"
# Vom ISO-Build geschrieben (testing oder release); fehlt sie, gilt testing
CHANNEL_FILE = Path(__file__).resolve().parent.parent / "channel"
# Voreinstellungen eines abgeleiteten Produkts (ISO-Bau: INSTALL_DEFAULTS),
# auf der ISO /usr/share/bashclub-install/defaults.d/*.yaml: gelten für alles,
# was die Konfiguration nicht selbst setzt
DEFAULTS_DIR = Path(__file__).resolve().parent.parent / "defaults.d"


# Kernel-Linien (bashclub-zfs-kernel): stable und current („aktuell“, aus
# <suite>-backports). Der Eintrag „neue Hardware“ im Bootmenü der ISO setzt
# bashclub.kernel=current auf der Kernel-Zeile
KERNEL_LINES = ("stable", "current")
CMDLINE = Path("/proc/cmdline")


def boot_kernel_line(cmdline=None):
    """Kernel-Linie aus dem Bootmenü (bashclub.kernel=current), sonst None."""
    try:
        words = Path(cmdline or CMDLINE).read_text().split()
    except OSError:
        return None
    for word in words:
        if word.startswith("bashclub.kernel="):
            line = word.split("=", 1)[1]
            return line if line in KERNEL_LINES else None
    return None


def iso_channel():
    try:
        channel = CHANNEL_FILE.read_text().strip()
    except FileNotFoundError:
        return "testing"
    return channel if channel in ("testing", "release") else "testing"
ERROR, WARNING = "FEHLER", "WARNUNG"
BOOT_LAYOUTS = ("single", "mirror", "raid10")
MIN_DISKS = {"single": 1, "mirror": 2, "raidz1": 3, "raidz2": 4, "raidz3": 5}


class ConfigError(Exception):
    pass


@dataclass
class Finding:
    level: str
    path: str
    message: str

    def __str__(self):
        return f"{self.level} {self.path}: {self.message}"


def load(path):
    try:
        data = yaml.safe_load(Path(path).read_text())
    except OSError as e:
        raise ConfigError(f"{path}: {e.strerror}") from e
    except yaml.YAMLError as e:
        raise ConfigError(f"{path}: kein gültiges YAML: {e}") from e
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: erwartet eine Zuordnung (key: value) auf oberster Ebene")
    return data


def merge(defaults, data):
    """data über defaults: Zuordnungen werden zusammengeführt, alles andere
    (Werte, Listen) aus data ersetzt den Wert aus defaults."""
    result = copy.deepcopy(defaults)
    for key, value in data.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def defaults(directory=None):
    """Voreinstellungen aus <directory>/*.yaml (alphabetisch, spätere
    Dateien gewinnen) → (dict, [Finding])."""
    directory = Path(directory or DEFAULTS_DIR)
    result, findings = {}, []
    for path in sorted(directory.glob("*.yaml")) if directory.is_dir() else []:
        try:
            data = load(path)
        except ConfigError as e:
            findings.append(Finding(ERROR, f"defaults.d/{path.name}", str(e)))
            continue
        result = merge(result, data)
    return result, findings


# Typen von debconf-set-selections (debconf-devel(7)); seen setzt nur die
# Markierung „gesehen“
DEBCONF_TYPES = ("boolean", "string", "select", "multiselect", "password", "note", "text", "title", "error", "seen")


def debconf(directory=None):
    """Vorbelegungen für debconf aus <directory>/*.debconf (alphabetisch),
    Zeilen wie bei debconf-set-selections: <paket> <frage> <typ> <wert>.
    Der Installer spielt sie im Ziel ein, bevor er die Zusatzpakete
    installiert → (Text, [Finding]); Kommentare und Leerzeilen fallen weg."""
    directory = Path(directory or DEFAULTS_DIR)
    lines, findings = [], []
    for path in sorted(directory.glob("*.debconf")) if directory.is_dir() else []:
        for number, line in enumerate(path.read_text().splitlines(), 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            fields = line.split(None, 3)
            where = f"defaults.d/{path.name}:{number}"
            if len(fields) < 3:
                findings.append(Finding(ERROR, where, f"erwartet <paket> <frage> <typ> [<wert>]: {line}"))
            elif fields[2] not in DEBCONF_TYPES:
                findings.append(Finding(ERROR, where, f"unbekannter Typ {fields[2]} ({', '.join(DEBCONF_TYPES)})"))
            elif fields[2] in ("boolean", "seen") and (fields[3:] or [""])[0] not in ("true", "false"):
                findings.append(Finding(ERROR, where, f"{fields[2]} braucht true oder false: {line}"))
            else:
                lines.append(line)
    return "".join(f"{line}\n" for line in lines), findings


def split_hostname(data, where="hostname"):
    """hostname mit Domain (srv1.firma.de) → hostname srv1, domain firma.de;
    → (data, [Finding]). Eine abweichende domain daneben ist ein Fehler."""
    host = data.get("hostname")
    if not isinstance(host, str) or "." not in host.rstrip("."):
        return data, []
    short, _dot, domain = host.rstrip(".").partition(".")
    if isinstance(data.get("domain"), str) and data["domain"] not in ("", domain):
        return data, [Finding(ERROR, where, f"{host} passt nicht zu domain {data['domain']}")]
    return {**data, "hostname": short, "domain": domain}, []


def check(data, disks, defaults_dir=None):
    """Gibt (Konfiguration mit Standardwerten, [Finding]) zurück; disks aus
    discover(). Voreinstellungen aus defaults.d gelten, wo data nichts setzt."""
    preset, findings = defaults(defaults_dir)
    findings += debconf(defaults_dir)[1]
    # Vor dem Zusammenführen: hostname mit Domain bringt seine Domain mit,
    # auch gegen eine domain aus defaults.d
    preset, more = split_hostname(preset, "defaults.d/hostname")
    findings += more
    data, more = split_hostname(data)
    findings += more
    if findings:
        return None, findings
    data = merge(preset, data)
    schema = json.loads(SCHEMA.read_text())
    findings = [Finding(ERROR, "/".join(map(str, e.absolute_path)) or "(Wurzel)", e.message)
                for e in sorted(jsonschema.Draft202012Validator(schema).iter_errors(data),
                                key=lambda e: list(e.absolute_path))]
    if findings:
        return None, findings
    config = _defaults(schema, copy.deepcopy(data))
    findings += _pools(config, disks)
    if config["country"] not in regions.COUNTRIES:
        findings.append(Finding(WARNING, "country", f"{config['country']} ist nicht in der Länderliste; "
                                "timezone und keyboard bitte angeben"))
    zoneinfo = Path("/usr/share/zoneinfo")
    if zoneinfo.is_dir() and not (zoneinfo / config["timezone"]).is_file():
        findings.append(Finding(ERROR, "timezone", f"unbekannte Zeitzone {config['timezone']}"))
    if config.get("domain") and len(f"{config['hostname']}.{config['domain']}") > 253:
        findings.append(Finding(ERROR, "domain", f"{config['hostname']}.{config['domain']} ist länger als 253 Zeichen"))
    for user in config["users"]:
        if user["name"] == "root":
            findings.append(Finding(ERROR, "users", "root ist kein zusätzlicher Benutzer (Schlüssel für root: ssh_authorized_keys)"))
    if not config["ssh_authorized_keys"] and not any(
            u.get("password_hash") or u["ssh_authorized_keys"] for u in config["users"]):
        findings.append(Finding(ERROR, "users", "kein Zugang: ein Benutzer mit password_hash oder ein SSH-Schlüssel ist nötig"))
    network = config["network"]
    if not network["dhcp"] and "address" not in network:
        findings.append(Finding(ERROR, "network", "ohne dhcp braucht es address (z. B. 192.168.10.5/24)"))
    for key, parse in (("address", net_mod.parse_address), ("gateway", net_mod.parse_ip)):
        if network.get(key):
            try:
                parse(network[key])
            except ValueError as e:
                findings.append(Finding(ERROR, "network", f"{key} {network[key]}: {e}"))
    for server in network["dns"]:
        try:
            net_mod.parse_ip(server)
        except ValueError as e:
            findings.append(Finding(ERROR, "network", f"dns {server}: {e}"))
    return config, findings


def _defaults(schema, config):
    for key, prop in schema["properties"].items():
        if "default" in prop and key not in config:
            config[key] = copy.deepcopy(prop["default"])
    pool_schema = schema["properties"]["pools"]["items"]["properties"]
    for pool in config["pools"]:
        for key, prop in pool_schema.items():
            if "default" in prop and key not in pool:
                pool[key] = copy.deepcopy(prop["default"])
        if not pool["boot"]:
            pool.setdefault("mountpoint", f"/{pool['name']}")
    network = schema["properties"]["network"]["properties"]
    for key, prop in network.items():
        if "default" in prop:
            config["network"].setdefault(key, copy.deepcopy(prop["default"]))
    for key, prop in schema["properties"]["updates"]["properties"].items():
        if "default" in prop:
            config["updates"].setdefault(key, copy.deepcopy(prop["default"]))
    country = regions.COUNTRIES.get(config["country"])
    if country:
        config.setdefault("timezone", country[1][0])
        config.setdefault("keyboard", country[2])
    config.setdefault("timezone", "Etc/UTC")
    config.setdefault("keyboard", "us")
    config.setdefault("locale", regions.locale_for(config["language"], config["country"]))
    repo = schema["properties"]["bashclub_repo"]["properties"]
    for key, prop in repo.items():
        if "default" in prop:
            config["bashclub_repo"].setdefault(key, copy.deepcopy(prop["default"]))
    config["bashclub_repo"].setdefault("channel", iso_channel())
    config.setdefault("kernel_line", boot_kernel_line() or "stable")
    user_schema = schema["properties"]["users"]["items"]["properties"]
    for user in config["users"]:
        for key, prop in user_schema.items():
            if "default" in prop:
                user.setdefault(key, copy.deepcopy(prop["default"]))
    hooks = schema["properties"]["hooks"]["properties"]
    for key, prop in hooks.items():
        config["hooks"].setdefault(key, copy.deepcopy(prop["default"]))
    return config


def _disk_names(pool, path, disks):
    """Namen der Platten vereinheitlichen (in pool["disks"]): /dev/vda oder ein
    anderer Name derselben Platte wird zum Namen aus discover() (by-id, ohne
    by-id by-path). So nutzen Pool, ESP und Bootloader denselben stabilen Namen."""
    findings = []
    for j, name in enumerate(pool["disks"]):
        new = canonical(name, disks)
        if new != name:
            pool["disks"][j] = new
            findings.append(Finding(WARNING, f"{path}/disks/{j}", f"{name} wird als {new} verwendet"))
        disk = disks.get(new)
        if disk is not None and disk.kind == KERNEL:
            findings.append(Finding(WARNING, f"{path}/disks/{j}", (
                f"{new} hat weder /dev/disk/by-id noch /dev/disk/by-path; der Kernelname kann sich "
                "beim nächsten Start ändern (ZFS findet den Pool trotzdem)")))
        elif disk is not None and disk.kind != BY_ID:
            findings.append(Finding(WARNING, f"{path}/disks/{j}", (
                f"{new}: keine Seriennummer (kein /dev/disk/by-id), Name nach Anschluss")))
    return findings


def _pools(config, disks):
    findings = []
    boot = [p for p in config["pools"] if p["boot"]]
    if len(boot) != 1:
        findings.append(Finding(ERROR, "pools", f"genau ein Pool braucht boot: true, gefunden {len(boot)}"))
    names = [p["name"] for p in config["pools"]]
    for name in sorted({n for n in names if names.count(n) > 1}):
        findings.append(Finding(ERROR, "pools", f"Poolname {name} mehrfach"))
    owner = {}
    for i, pool in enumerate(config["pools"]):
        path = f"pools/{i}"
        findings += _disk_names(pool, path, disks)
        layout, count = pool["layout"], len(pool["disks"])
        if pool["boot"] and layout not in BOOT_LAYOUTS:
            findings.append(Finding(ERROR, f"{path}/layout", (
                f"{layout} taugt nicht für den Boot-Pool; erlaubt sind {', '.join(BOOT_LAYOUTS)}. "
                "RAIDZ nur für Datenpools")))
        if layout == "raid10":
            width = pool["width"]
            if count < 2 * width or count % width:
                findings.append(Finding(ERROR, f"{path}/disks", (
                    f"raid10 mit {width}er-Mirrors braucht ein Vielfaches von {width} Platten, "
                    f"mindestens {2 * width}; angegeben {count}")))
        elif layout == "single" and count != 1:
            findings.append(Finding(ERROR, f"{path}/disks", f"single nimmt genau eine Platte, angegeben {count}"))
        elif count < MIN_DISKS[layout]:
            findings.append(Finding(ERROR, f"{path}/disks",
                                    f"{layout} braucht mindestens {MIN_DISKS[layout]} Platten, angegeben {count}"))
        sizes = []
        for j, name in enumerate(pool["disks"]):
            disk_path = f"{path}/disks/{j}"
            disk = disks.get(name)
            if disk is None:
                findings.append(Finding(ERROR, disk_path, f"{name} nicht gefunden"))
                continue
            # Über das echte Gerät: eine Platte hat mehrere by-id-Namen
            if disk.path in owner:
                findings.append(Finding(ERROR, disk_path, (
                    f"{name} ({disk.path}) steckt schon in Pool {owner[disk.path]}")))
                continue
            owner[disk.path] = pool["name"]
            sizes.append(disk.size)
            if disk.mounted:
                findings.append(Finding(ERROR, disk_path, (
                    f"{name} ist in Benutzung ({', '.join(disk.mounted)}); solche Platten löscht "
                    "der Installer nie, auch nicht mit wipe: true")))
            elif disk.in_use and not config["wipe"]:
                findings.append(Finding(ERROR, disk_path, (
                    f"{name} ist belegt ({'; '.join(disk.in_use)}); löschen nur mit wipe: true")))
        if len(sizes) > 1 and min(sizes) < 0.9 * max(sizes):
            findings.append(Finding(WARNING, f"{path}/disks", (
                f"Platten unterschiedlich groß ({human(min(sizes))} bis {human(max(sizes))}); "
                "die kleinste bestimmt die nutzbare Größe")))
    return findings
