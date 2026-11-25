# Wiederherstellung von der ISO

Menüeintrag „Wiederherstellung / Recovery“ der ISO von bashclub OS und jedes abgeleiteten Produkts (z. B. Havora, ADR 0010 und 0025 in freehold-docs). Ziel: ein Server, der nicht mehr startet oder dessen Daten gesperrt sind, lässt sich ohne das Rettungssystem des Providers reparieren, an der Konsole oder per SSH.

## Starten

- **ISO einlegen** (VPS: ISO beim Provider einbinden bzw. per URL laden; eigene Hardware: USB-Stick oder Ventoy) und davon starten.
- **UEFI** (GRUB): Eintrag „Wiederherstellung / Recovery“ oder Taste `r`. Secure Boot geht wie beim Installer; ohne eingeschriebenen bashclub-Schlüssel lädt das ZFS-Modul nicht (dann zuerst „bashclub-Schlüssel einschreiben“).
- **BIOS** (isolinux): Eintrag „Wiederherstellung / Recovery“ oder Taste `w`.
- Auf tty1 erscheint das Menü in der Sprache der Wahl; tty2–6 und die serielle Konsole bieten wie im Installer eine Anmeldung (`user`/`live`, sudo).
- Kernel-Zeile, optional: `bashclub.recovery.keys=<URL>` öffnet SSH beim Start mit den öffentlichen Schlüsseln von dort.

## Typische Abläufe

**Server startet nach einem Update nicht mehr** (Probe-Boot hat nicht gegriffen, z. B. ohne Watchdog):
1. Pool importieren → schreibbar.
2. Boot Environments → „auf einen Snapshot zurück: als neues Boot Environment“ → den Snapshot `@apt-…` vor dem Update wählen. Das bisherige BE bleibt zur Analyse erhalten.
3. Pools exportieren und neu starten.

**ZFSBootMenu fehlt oder ist beschädigt** (Firmware findet nichts, ESP kaputt):
1. Pool importieren → schreibbar (hängt das System unter `/mnt` ein).
2. Bootloader neu schreiben; nur bei beschädigtem FAT „ESPs neu formatieren“ (Bestätigungswort).
3. Neustart: unter UEFI setzt die Wiederherstellung `BootNext` auf den Eintrag `<marke> 1`, die ISO darf eingelegt bleiben. Unter BIOS die ISO entfernen bzw. im Bootmenü der Firmware die Platte wählen.

**Daten gesperrt** (Tang nicht erreichbar, Schlüsselbindung defekt):
1. Pool importieren.
2. Daten entsperren → Wiederherstellungsschlüssel: Zeile für Zeile vom Ausdruck, je 16 Zeichen und die 2 Prüfzeichen dahinter (Leerzeichen egal). Eine falsch getippte Zeile meldet das Menü sofort. Ohne Ausdruck geht es nur über eine Clevis-Bindung (Tang erreichbar) oder die Passphrase. Ohne Schlüssel sind verschlüsselte Daten nicht lesbar – auch nicht für den Dienstleister.
3. Danach z. B. Diagnose, Daten sichern oder chroot.

**Hilfe von außen** (VPS, nur Provider-Konsole, keine Zwischenablage):
1. Netzwerk einrichten (DHCP kommt meist von selbst; sonst `nmtui`).
2. SSH-Zugang öffnen: öffentlichen Schlüssel von einer Adresse laden (kurz zu tippen, z. B. `https://github.com/<name>.keys`) oder Einmal-Passwort (4 × 4 Zeichen ohne verwechselbare Zeichen) für den Nutzer `recovery`.
3. Die Fingerabdrücke der Host-Schlüssel stehen auf dem Schirm; die Gegenseite vergleicht sie beim ersten Verbinden und arbeitet mit `sudo bashclub-recovery` (dasselbe Menü) weiter.
4. Nach der Arbeit „SSH-Zugang schließen“ (Schlüssel, Nutzer und Passwort weg); ein Neustart löscht ohnehin alles.

## Sicherheit

- Nichts geschieht ohne Auswahl im Menü; Löschendes (ESP formatieren, `zfs rollback`) nur nach Abtippen, ohne Menü nur mit `--yes`. Zurückrollen geht standardmäßig als Klon.
- Kein Pool wird automatisch importiert. Ein Pool, der „von einem anderen System“ benutzt scheint und dessen Hostid nicht lesbar ist, wird nur nach ausdrücklicher Frage mit `-f` importiert.
- Schlüssel gehen nur über stdin an `zfs load-key`, nie als Argument, nie ins Protokoll (`/var/log/bashclub-recovery.log` enthält nur Befehle) und nie in die Diagnose.
- SSH: auf der ISO keine Host-Schlüssel, sshd maskiert; root nur mit Schlüssel; Passwort nur für `recovery`, nie für `user`. Alles im RAM.

## Befehle

```
bashclub-recovery                              # Menü
bashclub-recovery status
bashclub-recovery import [--readonly] [--force] [--no-mount] [--be BE] rpool   # oder die GUID, wenn mehrere Pools „rpool“ heißen
printf '%s\n' '<ausdruck>' | bashclub-recovery unlock --recovery-key rpool/hv
bashclub-recovery unlock --clevis /mnt/etc/havora/key.jwe rpool/hv
bashclub-recovery be list | activate <be> | clone <snapshot> [--name N] | rollback <snapshot> --yes
bashclub-recovery boot [--no-bios] [--no-efi] [--format --yes]
bashclub-recovery scrub rpool
bashclub-recovery diagnose [--to VERZEICHNIS]
bashclub-recovery ssh on [--key-url URL] [--key 'ssh-ed25519 …'] [--password] | ssh off
bashclub-recovery export | reboot | poweroff
```

## Für abgeleitete Produkte

- Name, Farben, Logo: aus `product.env` wie beim Installer.
- `RECOVERY_KEY_CHECK`: Präfix der Prüfzeichen auf dem Ausdruck (`havora-recovery`, ADR 0025).
- `RECOVERY_KEY_JWE`: Clevis-Bindungen im installierten System, z. B. für Havora `"/etc/havora/key.jwe /etc/havora/key.jwe.neu"`.
- `RECOVERY_D=<verzeichnis>` beim ISO-Bau: eigene Menüpunkte (ausführbare Dateien, `# label: …`, `# label[en]: …`), aufgerufen mit `BASHCLUB_RECOVERY_ROOT`, `BASHCLUB_RECOVERY_POOLS`, `BASHCLUB_RECOVERY_LANGUAGE`.

## Test

`test/recovery-vm.sh <iso>` auf dem Proxmox der Sandbox, mit der gemeinsamen VM-Sperre und den Speichergrenzen:

```
flock -w 3600 /run/havora-e2e-vm.lock env VMIDS="9520 9521" STORAGE=e2e timeout 5400 sh test/recovery-vm.sh <iso>
```

Je Firmware: unbeaufsichtigt installieren (Mirror) → `rpool/hv` verschlüsselt (passphrase, 64 Hex) mit Datei, Snapshot `@vorher`, danach eine Datei, ZFSBootMenu und UEFI-Einträge gelöscht → Wiederherstellung (UEFI über das GRUB-Menü und Taste `r`, BIOS per Kernel-Zeile mit `bashclub.recovery.keys`) → per SSH: nur lesend und schreibbar importieren (Hostid übernommen), Tippfehler und fremder Schlüssel abgewiesen, mit Wiederherstellungsschlüssel entsperrt, BE aus `@vorher` geklont, Bootloader neu, Diagnose ohne Schlüssel, Einmal-Passwort (recovery ja, user nein), SSH geschlossen → Neustart über die serielle Konsole → System aus dem neuen BE, Datei weg, ZBM auf beiden ESPs, Daten mit dem Schlüssel lesbar.

### Testprotokoll

**2026-11-11, Lauf 1** (ISO …-20261111-2036, pvebuild, VMs 9520/9521 auf `e2e`):
- UEFI: Installation, verschlüsselte Daten, Snapshot, ZFSBootMenu gelöscht – OK. Wiederherstellung über das echte GRUB-Menü (Taste `r`): Menü in den Markenfarben, `bashclub.mode=recovery`, SSH per Befehl über die serielle Konsole – OK. Weitere Prüfungen scheiterten am Testskript (Adresse des Live-Systems farbig ausgegeben, behoben).
- BIOS (Kernel-Zeile mit `bashclub.recovery.keys`): Installation bis Menü in Markenfarben OK, SSH öffnete sich selbst. Von Hand weiter: Status, nur lesend importieren (System unter `/mnt`, Datei da), exportieren, schreibbar importieren (Daten gesperrt gemeldet), falsche Eingabe abgewiesen, BE aus `@vorher` geklont (bootfs), Bootloader mit syslinux auf beiden ESPs neu geschrieben, Diagnose-Archiv vollständig – OK.
- **Gefunden:** Nach dem chroot hängte das `umount` über die Mount-Propagation `/dev/pts` und `/run` des Live-Systems mit aus (danach `sudo` ohne PTY, sshd startete nicht mehr). Behoben: Bind-Mounts mit `--make-rslave`; Unit-Test dazu.

**Läufe 2–5** (2026-11-12) fanden und behoben:
- Diagnose brach an Bytes im Journal ab, die kein UTF-8 sind → Ausgaben mit `errors=replace`.
- Hostid: `lsblk` lieferte im Live-System kein Label → Kandidaten aus `lsblk` und `blkid`, Pool-Name aus dem Label von `zdb -l`.
- `zpool export` (auch `-f`) meldete „pool is busy“: systemd-logind, NetworkManager, hostnamed und udev-worker hielten in ihren eigenen Mount-Namensräumen Kopien der Pool-Mounts → vor dem Import liegt ein privates tmpfs auf `/mnt`, Mounts darunter gelangen nicht in andere Namensräume. `reboot`/`poweroff` exportieren notfalls mit `-f` und nennen sonst, wer den Pool hält.
- Einmal eine hängende UEFI-Installation (> 20 min, Lauf 2); der Test wartet jetzt bis 40 min und bricht den Teil mit Bildschirmfoto ab.

**Lauf 6** (2026-11-12, ISO …-20261112-1904, Commit d9c8887): **51 OK, 0 Fehler** (UEFI und BIOS, 13 min). UEFI: Wiederherstellung über das GRUB-Menü, SSH per serieller Konsole, Import ro/rw mit Hostid aus dem Label, Ausdruck mit Tippfehler und fremdem Schlüssel abgewiesen, richtiger Schlüssel entsperrt, BE-Klon, ZFSBootMenu/syslinux und UEFI-Einträge neu, Diagnose ohne Schlüssel, Einmal-Passwort (recovery ja, user nein), SSH geschlossen, Neustart per BootNext („bashclub 1“) ins neue BE, Datei weg, ZBM auf beiden ESPs aktuell, Daten weiter lesbar. BIOS: dasselbe über die Kernel-Zeile (SSH öffnet sich selbst), Ausschalten nach Export, Start von der Platte.

Befund nebenbei (nicht Teil dieses PRs): Im Pool-Label aller Testinstallationen steht dieselbe Hostid `580a1100`, `/etc/hostid` der installierten Systeme weicht davon ab.

Nicht getestet: Secure Boot mit der Wiederherstellung (gleicher Kernel und Startweg wie der Installer), Clevis/Tang-Entsperren, Diagnose auf USB-Stick bzw. per scp, Übersetzungen außer Deutsch am Bildschirm.
