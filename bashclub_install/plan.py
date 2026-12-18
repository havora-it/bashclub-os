"""Plan der Installation: je Platte, was passiert, und die Befehle dazu.

Der Trockenlauf zeigt genau diesen Plan; install führt ihn aus. Pools werden
mit -R /mnt angelegt, das neue System liegt danach unter /mnt.
"""

from dataclasses import dataclass, field

from bashclub_install.disks import human, partition
from bashclub_install.i18n import _

TARGET = "/mnt"
# Gemeinsame Dataset-Eigenschaften aller Pools (OpenZFS-Empfehlungen für Linux)
ROOT_PROPERTIES = {"acltype": "posixacl", "xattr": "sa", "dnodesize": "auto", "normalization": "formD",
                   "relatime": "on", "compression": "zstd"}


# Datasets außerhalb der Boot Environments: Ein Rückfall auf ein älteres BE
# (Snapshot vor apt, Probe-Boot) setzt das System zurück, nicht Benutzerdaten,
# Logs und Container. <pool>/<name> → Mountpoint; /var ist nur Elternteil
SHARED = (("home", "/home"), ("home/root", "/root"), ("var/log", "/var/log"),
          ("var/lib/containers", "/var/lib/containers"))


@dataclass
class Step:
    text: str
    argv: list = field(default_factory=list)


def vdevs(layout, devices, width=2):
    """Vdev-Angabe für zpool create."""
    if layout == "single":
        return list(devices)
    if layout == "mirror":
        return ["mirror", *devices]
    if layout == "raid10":
        spec = []
        for i in range(0, len(devices), width):
            spec += ["mirror", *devices[i:i + width]]
        return spec
    return [layout, *devices]


def build(config, disks):
    steps = []
    for pool in config["pools"]:
        for name in pool["disks"]:
            disk = disks[name]
            if disk.in_use:
                steps.append(Step(_("{disk}: löschen ({content})").format(disk=name, content="; ".join(disk.in_use)),
                                  ["wipefs", "-a", name]))
                steps.append(Step("", ["sgdisk", "--zap-all", name]))
    for pool in config["pools"]:
        steps += _boot_pool(config, pool, disks) if pool["boot"] else _data_pool(pool, disks)
    return steps


def _pool_options(pool):
    argv = ["-o", f"ashift={pool['ashift']}", "-o", "autotrim=on", "-o", f"compatibility={pool['compatibility']}"]
    for key, value in {**ROOT_PROPERTIES, **pool["properties"]}.items():
        argv += ["-O", f"{key}={value}"]
    return argv


def _describe(pool, disks):
    names = ", ".join(f"{d} ({human(disks[d].size)} {disks[d].model})".rstrip() for d in pool["disks"])
    shape = pool["layout"]
    if pool["layout"] == "raid10":
        shape += " " + _("aus {width}er-Mirrors").format(width=pool["width"])
    return _("Pool {name}: {shape} über {disks}").format(name=pool["name"], shape=shape, disks=names)


def _boot_pool(config, pool, disks):
    steps = [Step(_describe(pool, disks) + "; " + _("je Platte ESP {size} + ZFS").format(size=config["esp_size"]))]
    bios = "bios" in config["firmware"]
    for name in pool["disks"]:
        argv = ["sgdisk", "-n", f"1:1M:+{config['esp_size']}", "-t", "1:EF00", "-c", "1:ESP",
                "-n", "2:0:0", "-t", "2:BF00", "-c", "2:ZFS"]
        if bios:
            # syslinux auf der ESP startet nur mit gesetztem „legacy BIOS bootable“
            argv += ["-A", "1:set:2"]
        steps.append(Step(_("{disk}: partitionieren").format(disk=name), argv + [name]))
    steps.append(Step(_("Partitionen abwarten"), ["udevadm", "settle"]))
    for name in pool["disks"]:
        esp = partition(name, 1)
        steps.append(Step(_("{disk}: FAT32 für die ESP").format(disk=esp), ["mkfs.vfat", "-F", "32", "-n", "ESP", esp]))
    parts = [partition(name, 2) for name in pool["disks"]]
    steps.append(Step(_("Pool {name} anlegen").format(name=pool["name"]), [
        "zpool", "create", "-f", *_pool_options(pool), "-O", "canmount=off", "-O", "mountpoint=none",
        "-R", TARGET, pool["name"], *vdevs(pool["layout"], parts, pool["width"])]))
    root = f"{pool['name']}/ROOT"
    steps += [
        Step(_("Boot Environments"), ["zfs", "create", "-o", "canmount=off", "-o", "mountpoint=none", root]),
        Step("", ["zfs", "create", "-o", "canmount=noauto", "-o", "mountpoint=/", f"{root}/debian"]),
        Step("", ["zpool", "set", f"bootfs={root}/debian", pool["name"]]),
        Step("", ["zfs", "mount", f"{root}/debian"]),
    ]
    # Ein Datenpool mit demselben Mountpoint übernimmt ihn
    taken = {p.get("mountpoint") for p in config["pools"] if not p["boot"]}
    shared = [(name, path) for name, path in SHARED if path not in taken]
    if shared:
        steps.append(Step(_("Datasets außerhalb der Boot Environments: {paths}").format(
            paths=", ".join(path for _name, path in shared))))
        parents = set()
        for name, path in shared:
            parent = name.rsplit("/", 1)[0] if "/" in name else None
            while parent and parent not in parents and parent not in dict(shared):
                # Elternteil ohne eigenes Einhängen (var, var/lib), Mountpoint vererbt sich
                steps.append(Step("", ["zfs", "create", "-o", "canmount=off", "-o", f"mountpoint=/{parent}",
                                       f"{pool['name']}/{parent}"]))
                parents.add(parent)
                parent = parent.rsplit("/", 1)[0] if "/" in parent else None
            steps.append(Step("", ["zfs", "create", "-o", f"mountpoint={path}", f"{pool['name']}/{name}"]))
        if ("home/root", "/root") in shared:
            steps.append(Step("", ["chmod", "700", f"{TARGET}/root"]))
    return steps


def _data_pool(pool, disks):
    # Datenpools: ganze Platten, ZFS legt die Partitionen selbst an
    return [Step(_describe(pool, disks) + ", " + _("eingehängt unter {path}").format(path=pool["mountpoint"]), [
        "zpool", "create", "-f", *_pool_options(pool), "-O", f"mountpoint={pool['mountpoint']}",
        "-R", TARGET, pool["name"], *vdevs(pool["layout"], pool["disks"], pool["width"])])]
