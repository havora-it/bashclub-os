# Umbenennung des Produkts

**Stand 2026-10-25:** Der Arbeitsname „Debian bashclub Edition“ ist durch **„bashclub OS“** (Zusatz „based on Debian“, technisch `bashclub-os`) ersetzt (Entscheidung Thorsten). Debians Markenrichtlinie erlaubt „Debian“ nicht als Teil eines Produktnamens ohne Zustimmung, beschreibend („based on Debian“) schon. Vor einem Produktivrelease kann der Name noch einmal wechseln (Kandidaten waren u. a. Pool OS, Poolcraft OS, Poolguard OS, Zettabyte OS, Zebian, Poolwart); dieses Dokument beschreibt, wie das sauber abläuft.

**Umstellung 2026-10-25 („bashclub OS“):** Weil der neue Name schon „bashclub“ trägt, bleiben die Paketnamen `bashclub-base`, `-branding-default`, `-boot-env`, `-zfsbootmenu`, `-zfs-kernel` unverändert. Umgestellt: `product.env`, Metapaket `bashclub-debian` → `bashclub-os` (altes als Übergangspaket), Repo `bashclub/bashclub-debian` → `bashclub/bashclub-os`, ISO-Dateien `bashclub-os-…`, Website `/debian/` → `/os/`, Doku. Die alte feste ISO-Adresse `bashclub-debian-trixie-latest-amd64.iso` wird nicht mehr aktualisiert.

Vor einer weiteren Festlegung: Name im DPMA- und EUIPO-Register (Klasse 9 und 42) und als Domain prüfen.

## Was umbenannt wird und was bleibt

**bashclub bleibt Lieferant**, das Produkt bekommt den neuen Namen:

| Bleibt „bashclub“ | Wird umbenannt |
|---|---|
| Orga `bashclub`, `apt.bashclub.org`, `repo.bashclub.org` | Anzeigename (motd, `/etc/issue`, Installer, Bootmenü und Splash der ISO, Website, Doku) |
| `bashclub-archive-keyring` (Schlüssel von apt.bashclub.org) | Repo `bashclub-debian` → `<slug>` |
| Signierschlüssel „bashclub-Schlüssel“ (MOK) | ISO-Dateien `bashclub-debian-<suite>-…` → `<slug>-<suite>-…` |
| `/etc/bashclub/` (teilt sich das Produkt mit bashclub-zsync) | Pakete `bashclub-base`, `bashclub-branding-default`, `bashclub-zfsbootmenu`, `bashclub-zfs-kernel` → `<slug>-…` (Entscheidung Thorsten: auch die Pakete) |
| Verzeichnis `EFI/bashclub/` auf den ESPs (UEFI-Herstellerverzeichnis) | Booteinträge „bashclub <n>“ → „<Name> <n>“ |
| | Website `/debian/` → `/<slug>/` (alte Adresse leitet weiter) |

`<Name>` ist der Anzeigename (z. B. „Pool OS“), `<slug>` die technische Form in Kleinbuchstaben (z. B. `poolos`).

## Eine Quelle für den Anzeigenamen

`product.env` im Repo enthält Anzeigenamen, Zusatz („based on Debian“) und technischen Namen. Daraus lesen der Installer (Titel, Logo), `bashclub-base` (Begrüßung) und `bashclub-branding-default` (`branding.sh`, `/etc/issue`), der ISO-Build (Bootmenü, Splash, Volume, Dateiname) und die Paketbeschreibungen. Die sichtbaren Texte wechseln damit mit einer Änderung an einer Datei; die Übersetzungen enthalten keinen Produktnamen.

## Ablauf der technischen Umbenennung

1. **`product.env`** auf den neuen Namen setzen. Ein Build zeigt danach überall den neuen Namen, Pakete und Repos heißen noch wie bisher.
2. **Pakete mit Übergang**, damit installierte Systeme per `apt upgrade` umziehen:
   - Die neuen Pakete (`<slug>-base` usw.) tragen `Provides`, `Replaces` und `Breaks` auf den alten Namen (`Breaks: bashclub-base (<< <neue Version>)`).
   - Die alten Namen bleiben eine Zeit lang als leere Übergangspakete (`Depends: <slug>-base`, `Section: oldlibs`), danach entfallen sie. Beim Kernel: `bashclub-zfs-kernel` hängt dann von `<slug>-zfs-kernel` ab; die OpenZFS-Pakete (`openzfs-*`) behalten ihre Namen.
   - Metapaket: heißt wie `BASE_SLUG`, wechselt also mit `product.env` den Namen. Das neue `<slug>` trägt `Provides`/`Replaces`/`Breaks: bashclub-debian`; `bashclub-debian` bleibt eine Zeit lang als Übergangspaket mit `Depends: <slug>` (eigener `control`-Eintrag in `packages/build.sh`).
   - Virtuelles Paket `bashclub-branding` → `<slug>-branding`; `havora-branding` stellt beide bereit, bis das alte entfällt.
   - Diversion von `/etc/issue`: Das `preinst` des neuen Branding-Pakets übernimmt sie auch vom alten Paketnamen (wie heute von der lokalen Diversion der Prototyp-Installationen: alte Diversion ohne Umbenennen entfernen, eigene anlegen).
   - Befehle: `bashclub-zbm-update` → `<slug>-zbm-update`, der alte Name bleibt als Verweis. `bashclub-ssh-keyonly`, `-mok-enroll`, `-wifi-setup` bleiben (Werkzeuge des Lieferanten) oder bekommen ebenso einen Verweis.
3. **Booteinträge:** `bashclub-zbm-update` legt Einträge mit neuem Namen an (Abgleich über Pfad und Partition, nicht über den Namen) und entfernt die alten mit demselben Pfad; die Bootreihenfolge bleibt.
4. **Repo umbenennen** (`bashclub/bashclub-debian` → `bashclub/<slug>`): Forgejo leitet die alte Adresse weiter. Danach in den Pipelines (`git clone`), in `bashclub-ci`, auf der Website und in der Doku die neue Adresse eintragen.
5. **ISO:** Dateiname aus `product.env`. Die feste Adresse `…-latest-amd64.iso` gibt es für eine Übergangszeit unter altem und neuem Namen (zweiter Upload in Pulp, belegt keinen zusätzlichen Platz).
6. **Website:** Projektseite `/<slug>/`, Caddy leitet `/debian/` dauerhaft weiter (`redir /debian/* /<slug>/ permanent`); Menü und Startseite anpassen.
7. **Pipelines:** Paketlisten (`PACKAGES` im Installer, `fetch-debs` in der ISO-Pipeline, Präfixe für `pulp-prune.py`, Eingangsliste der nächtlichen Prüfung).
8. **Test:** Der Update-Teil des VM-Tests (vorige testing-ISO, dann die neuen Pakete) prüft den Umzug von alten auf neue Paketnamen; dafür prüft er zusätzlich, dass die alten Namen nur noch als Übergangspakete installiert sind.
9. **Doku und ADR 0010** nachziehen; `grep -rI -e 'Debian bashclub Edition' -e 'bashclub-debian' -e 'bashclub-base' -e 'bashclub-branding'` über alle Repos muss danach nur noch Übergangsstellen finden.

Havora Workspace (`havora-iso`, `havora-branding`) folgt denselben Schritten; dort ändert sich nur der Name der Basis.

## Abgeleitete Produkte statt Umbenennung

Ein Produkt auf bashclub OS benennt nichts um: Es legt eine eigene `product.env` über die des Repos (`PRODUCT_ENV` beim ISO-Bau) und setzt dort Anzeigenamen und ISO-Namen (`PRODUCT_*`), Branding von Bootmenü und Installer (`ISO_SPLASH`, `ACCENT_COLOR`, `INSTALLER_*`, `CONSOLE_PALETTE`) und sein ZFSBootMenu-Paket (`ZBM_PACKAGE`). Das Metapaket der Basis heißt weiter `BASE_SLUG` (`bashclub-os`), die eigenen Pakete kommen über `EXTRA_DEBS`/`EXTRA_PACKAGES` dazu, Voreinstellungen über `defaults.d` (`*.yaml` für den Installer, `*.debconf` für debconf-Vorbelegungen, die der Installer vor den Zusatzpaketen einspielt, z. B. damit das postinst eines Upstream-Pakets keine Rückfrage mit unerwünschter Vorgabe beantwortet). Details: README „Ableiten“.

Für eine echte Umbenennung von bashclub OS gilt: `PRODUCT_SLUG` und `BASE_SLUG` wechseln gemeinsam (Schritt 2, Metapaket), ISO-Name und Metapaket hängen nicht mehr aneinander.
