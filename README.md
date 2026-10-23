# bashclub-debian

**Debian bashclub Edition:** Debian mit Root auf ZFS, ZFSBootMenu, Boot Environments, Secure Boot. Installer und Live-/Recovery-ISO; Paketquelle `apt.bashclub.org`. Baut auf `bashclub-zfs-kernel` (Kernel mit signierten OpenZFS-Modulen) und `bashclub-zfsbootmenu` (signiertes ZBM-Image).

Stand: Installer `bashclub-install` mit Konfiguration, Prüfungen, Trockenlauf, interaktivem Assistenten und Installation (UEFI und BIOS, Mirror als Boot-Pool und Datenpools auf VM geprüft). Secure Boot mit MOK-Schlüssel auf VM geprüft. Boot-Environment-Werkzeug mit Probe-Boot und die ISO folgen.

## bashclub-install

```
bashclub-install disks                  # Platten: by-id, Größe, HDD/SSD, Modell, Belegung
bashclub-install validate install.yaml  # Konfiguration prüfen
bashclub-install plan install.yaml      # Trockenlauf: was mit welcher Platte passiert, mit Befehlen
bashclub-install wizard                 # interaktiv (whiptail), erzeugt install.yaml
bashclub-install install install.yaml --packages DIR --zbm DIR
```

`--packages`: bashclub-zfs-kernel und OpenZFS-Pakete, `--zbm`: Ergebnis von bashclub-zfsbootmenu. Beides kommt später aus `apt.bashclub.org` bzw. von der ISO.

- **Assistent:** Er fragt Hostname, Boot-Pool, beliebig viele Datenpools, Netzwerk und SSH-Schlüssel ab und schreibt dieselbe YAML-Datei wie für die unbeaufsichtigte Installation. Jede Platte erscheint einmal (lesbarster by-id-Name), Platten in Benutzung gar nicht. Angeboten werden nur Layouts, die zur Plattenzahl passen, für den Boot-Pool nie RAIDZ. Belegte Platten löscht er nur nach ausdrücklicher Rückfrage mit Liste. Am Ende stehen Prüfung und Plan.
- **Installation:**
  - Hostid.
  - Pools und Datasets nach Plan.
  - debootstrap der Suite.
  - Pakete: Kernel mit OpenZFS, shim, SSH.
  - systemd-networkd (DHCP oder fest), Anmeldung nur mit Schlüssel.
  - Jede ESP des Boot-Pools bekommt shim + signiertes ZFSBootMenu unter `EFI/bashclub/` und als Rückfall unter `EFI/BOOT/` (startet ohne NVRAM-Eintrag). Dazu je Platte ein UEFI-Booteintrag und für BIOS syslinux mit Kernel und initramfs von ZBM.
  - Alle Pools stehen in `/etc/zfs/zpool.cache` des neuen Systems und werden beim Start importiert.
  - Hooks `pre_partition`, `post_install` (im chroot) und `first_boot` (einmalige Unit).

Beispiel: Boot-Pool als Mirror auf zwei NVMe, Datenpool RAIDZ2 auf sechs Festplatten.

```yaml
version: 1
hostname: server
pools:
  - name: rpool
    boot: true
    layout: mirror
    disks: [/dev/disk/by-id/nvme-A, /dev/disk/by-id/nvme-B]
  - name: tank
    layout: raidz2
    disks: [/dev/disk/by-id/ata-1, /dev/disk/by-id/ata-2, /dev/disk/by-id/ata-3,
            /dev/disk/by-id/ata-4, /dev/disk/by-id/ata-5, /dev/disk/by-id/ata-6]
```

Schema: `schema/install.schema.json`. Standardwerte: `suite: trixie`, `esp_size: 2G`, `firmware: uefi+bios`, `ashift: 12`, Kompression zstd.

- **Layouts:**

  | Layout | Platten | Boot-Pool erlaubt |
  |---|---|---|
  | `single` | 1 | ja |
  | `mirror` | ≥ 2 | ja |
  | `raid10` | gestreifte Mirrors, Breite `width` (Standard 2), Vielfaches davon, ≥ 2 Mirrors | ja |
  | `raidz1` | ≥ 3 | nein, nur Datenpools |
  | `raidz2` | ≥ 4 | nein, nur Datenpools |
  | `raidz3` | ≥ 5 | nein, nur Datenpools |

- **Boot-Pool** (genau einer): Jede Platte bekommt eine ESP (`esp_size`, FAT32, für BIOS mit „legacy BIOS bootable“) und eine ZFS-Partition. Fällt eine Platte aus, startet der Server von einer anderen. Boot Environments unter `<pool>/ROOT/<name>`, `bootfs` zeigt auf das aktive.
- **Datenpools:** ganze Platten, eingehängt unter `mountpoint` (Standard `/<name>`).
- **Prüfungen vor jedem Schreibzugriff:**
  - Plattenzahl passt zum Layout.
  - Keine Platte in zwei Pools, verglichen über das echte Gerät, denn eine Platte hat mehrere by-id-Namen.
  - Platten nur über `/dev/disk/by-id`.
  - Warnung bei unterschiedlich großen Platten.
  - Belegte Platten nur mit `wipe: true`.
- **Nie gelöscht** werden Platten in Benutzung, auch nicht mit `wipe: true`: eingehängte Partitionen (auch über LVM, LUKS, md), Swap, Platten in importierten ZFS-Pools, das Installationsmedium.

## Tests

`test/install-vm.sh` (Proxmox der Sandbox, frische VM mit UEFI ohne Secure Boot): Installation Mirror-Boot-Pool + RAIDZ1-Datenpool, Start vom Mirror (Root, Kernel, ZFS 2.4.4, Pools ONLINE, Datenpool eingehängt, SSH nur mit Schlüssel, Booteinträge je Platte), Ausfall der ersten Boot-Platte (Start von der zweiten), BIOS über syslinux. Stand 2026-10-23: alle 15 Prüfungen grün. Unterwegs gefunden: Datenpools wurden beim Start nicht importiert (zfs-import-scan läuft nur ohne Cache-Datei) → Pools stehen jetzt in `zpool.cache`.


```
tests/run-in-container.sh        # pyflakes, shellcheck, pytest in debian:$SUITE (Standard trixie)
```

Geprüft auf einer Proxmox-VM mit sieben Platten (Sandbox, 2026-10-23): Erkennung mit by-id, Plan für Mirror + RAIDZ2; die laufende Systemplatte (`/`, `/boot/efi`) und eine Platte in einem importierten Pool werden auch mit `wipe: true` abgelehnt. Der erste Versuch hatte die Systemplatte nur als „belegt“ erkannt: `lsblk -J` liefert ohne die Spalte NAME eine flache Liste, die Zuordnung läuft jetzt über `PKNAME`.

`test/secureboot-vm.sh` (frische VM, OVMF mit Microsoft-Schlüsseln, Secure Boot an): Der Testschlüssel wird per MokManager eingeschrieben, `test/mokenroll.py` bedient ihn über die serielle Konsole. Danach lädt das signierte OpenZFS-Modul im Live-System, und die Installation läuft durch (Mirror). Das installierte System startet über shim → ZFSBootMenu (MOK) → kexec Debian-Kernel → ZFS-Modul (MOK), mit Lockdown. Ohne NVRAM-Einträge startet es über `EFI/BOOT/BOOTX64.EFI`. Stand 2026-10-23: alle 13 Prüfungen grün. Hinweis: Ein zusätzlich installiertes `zfs-dkms` überdeckt die signierten Module (`updates/dkms` hat Vorrang); das Metapaket `bashclub-zfs-kernel` schließt es deshalb aus.

## Lizenz

GPL-3.0-or-later (`LICENSE`).
