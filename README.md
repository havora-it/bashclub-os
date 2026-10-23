# bashclub-debian

**Debian bashclub Edition:** Debian mit Root auf ZFS, ZFSBootMenu, Boot Environments, Secure Boot. Installer und Live-/Recovery-ISO; Paketquelle `apt.bashclub.org`. Baut auf `bashclub-zfs-kernel` (Kernel mit signierten OpenZFS-Modulen) und `bashclub-zfsbootmenu` (signiertes ZBM-Image).

Stand: erste Bausteine des Installers `bashclub-install`. Konfiguration, Prüfungen, Platten-Erkennung und Trockenlauf; die Installation selbst, der interaktive Assistent und die ISO folgen.

## bashclub-install

```
bashclub-install disks                  # Platten: by-id, Größe, HDD/SSD, Modell, Belegung
bashclub-install validate install.yaml  # Konfiguration prüfen
bashclub-install plan install.yaml      # Trockenlauf: was mit welcher Platte passiert, mit Befehlen
```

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

```
tests/run-in-container.sh        # pyflakes, shellcheck, pytest in debian:$SUITE (Standard trixie)
```

Geprüft auf einer Proxmox-VM mit sieben Platten (Sandbox, 2026-10-23): Erkennung mit by-id, Plan für Mirror + RAIDZ2; die laufende Systemplatte (`/`, `/boot/efi`) und eine Platte in einem importierten Pool werden auch mit `wipe: true` abgelehnt. Der erste Versuch hatte die Systemplatte nur als „belegt“ erkannt: `lsblk -J` liefert ohne die Spalte NAME eine flache Liste, die Zuordnung läuft jetzt über `PKNAME`.

## Lizenz

GPL-3.0-or-later (`LICENSE`).
