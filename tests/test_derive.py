"""Haken für abgeleitete Produkte (README „Ableiten“): product.env darüber,
Voreinstellungen (defaults.d), Zusatzpakete, Marke von ZFSBootMenu."""

import subprocess
from pathlib import Path

import pytest

from bashclub_install import config as config_mod, install, product, wizard

ROOT = Path(__file__).resolve().parent.parent


def test_bashclub_values_are_the_default():
    """Ohne abgeleitetes Produkt sieht alles aus wie bisher."""
    assert product.BASE_SLUG == product.SLUG == "bashclub-os"
    assert product.ZBM_PACKAGE == "bashclub-zfsbootmenu" and product.EXTRA_PACKAGES == []
    assert wizard.LOGO == ("   ╭───────╮\n   │  >_   │   bashclub\n"
                           f"   ╰───────╯   {product.NAME}")
    assert wizard.BACKTITLE == f">_ bashclub  ·  {product.NAME}"
    assert wizard.NEWT_COLORS.startswith("root=lightgray,black roottext=brown,black ")
    assert "fullscale=,brown helpline=lightgray,black" in wizard.NEWT_COLORS
    assert product.PALETTE == [("0", "2a2c30"), ("3", "f07d1a"), ("4", "3b3e44"), ("7", "b8bbc0"),
                               ("8", "3b3e44"), ("B", "f7a35c")]
    assert "bashclub-zfsbootmenu" in install.PACKAGES and install.PACKAGES[-1] == "bashclub-os"


def _shell_values(path, keys):
    script = f". {path}; " + "; ".join(f'printf "%s\\0" "${k}"' for k in keys)
    out = subprocess.run(["sh", "-c", script], capture_output=True, text=True, check=True).stdout
    return dict(zip(keys, out.split("\0")))


def test_overlay_like_the_shell(tmp_path):
    """Auf der ISO stehen beide Dateien hintereinander: product.py liest wie
    die Shell (spätere Zuweisung gilt), nicht gesetzte Werte bleiben."""
    overlay = ('PRODUCT_NAME="Beispiel Workspace"\nPRODUCT_SLUG="beispiel-workspace"\n'
               'ZBM_PACKAGE="beispiel-zfsbootmenu"\nEXTRA_PACKAGES="beispiel-branding beispiel-core"\n'
               'INSTALLER_LOGO="  /^\\\\n / | @PRODUCT_NAME@"\n')
    merged = tmp_path / "product.env"
    merged.write_text((ROOT / "product.env").read_text() + "\n" + overlay)
    values = product.read(merged)
    keys = ["PRODUCT_NAME", "PRODUCT_SLUG", "BASE_SLUG", "ZBM_PACKAGE", "EXTRA_PACKAGES",
            "PRODUCT_TAGLINE", "ACCENT_COLOR", "INSTALLER_NEWT_COLORS", "CONSOLE_PALETTE", "INSTALLER_LOGO"]
    assert {k: values[k] for k in keys} == _shell_values(merged, keys)
    assert values["PRODUCT_NAME"] == "Beispiel Workspace" and values["BASE_SLUG"] == "bashclub-os"
    assert values["PRODUCT_TAGLINE"] == "based on Debian"
    assert product._text(values["INSTALLER_LOGO"], values["PRODUCT_NAME"]) == "  /^\n / | Beispiel Workspace"


def test_logo_lines_and_name():
    assert product._text("a\\nb @PRODUCT_NAME@", "X") == "a\nb X"


@pytest.mark.parametrize("value,ok", [("0=0b1a2e 3=F6C177 b=4a5b70", True), ("G=000000", False),
                                       ("3=f6c17", False), ("10=000000", False), ("3", False)])
def test_console_palette(value, ok):
    if ok:
        assert product.palette(value) == [("0", "0b1a2e"), ("3", "f6c177"), ("B", "4a5b70")]
    else:
        with pytest.raises(ValueError):
            product.palette(value)


def test_defaults_d_below_the_config(config, disks, tmp_path):
    """Voreinstellungen gelten, wo die Konfiguration nichts setzt; Zuordnungen
    werden zusammengeführt, Listen und Werte der Konfiguration gewinnen."""
    (tmp_path / "10-produkt.yaml").write_text(
        "hostname: beispiel\nupdates: {reboot: asap, time: '03:30'}\n"
        "hooks: {first_boot: ['echo produkt'], post_install: ['echo a']}\n"
        "ssh_authorized_keys: ['ssh-ed25519 AAAAprodukt produkt']\n")
    (tmp_path / "20-spaeter.yaml").write_text("hooks: {post_install: ['echo b']}\n")
    (tmp_path / "liesmich.txt").write_text("kein yaml, wird ignoriert")
    cfg, findings = config_mod.check(config, disks, defaults_dir=tmp_path)
    assert [f for f in findings if f.level == config_mod.ERROR] == []
    assert cfg["hostname"] == "beispiel"
    # updates: reboot aus der Konfiguration, time aus den Voreinstellungen
    assert cfg["updates"]["reboot"] == "window" and cfg["updates"]["time"] == "03:30"
    assert cfg["hooks"]["first_boot"] == ["echo produkt"] and cfg["hooks"]["post_install"] == ["echo b"]
    assert cfg["ssh_authorized_keys"] == ["ssh-ed25519 AAAAtest test"]


def test_defaults_d_errors(config, disks, tmp_path):
    (tmp_path / "10-kaputt.yaml").write_text("- keine\n- zuordnung\n")
    cfg, findings = config_mod.check(config, disks, defaults_dir=tmp_path)
    assert cfg is None and findings[0].path == "defaults.d/10-kaputt.yaml"
    (tmp_path / "10-kaputt.yaml").write_text("hostname: 5\n")
    cfg, findings = config_mod.check(config, disks, defaults_dir=tmp_path)
    assert cfg is None and findings[0].path == "hostname"


def test_without_defaults_d(config, disks, tmp_path):
    assert config_mod.check(config, disks, defaults_dir=tmp_path / "fehlt")[0]["hostname"] == \
        config_mod.check(config, disks)[0]["hostname"]


class _Runner:
    def __init__(self):
        self.calls, self.inputs = [], []

    def chroot(self, argv, input=None):
        self.calls.append(argv)
        self.inputs.append(input)


def test_extra_packages_after_own(tmp_path, monkeypatch):
    """Pakete von der ISO (EXTRA_DEBS) und EXTRA_PACKAGES kommen in einem
    eigenen Schritt nach den eigenen."""
    extra, cache = tmp_path / "extra", tmp_path / "cache"
    extra.mkdir()
    cache.mkdir()
    for name in ("beispiel-branding_0.1_all.deb", "beispiel-core_1.0_all.deb"):
        (extra / name).write_text(name)
    monkeypatch.setattr(product, "EXTRA_PACKAGES", ["htop"])
    runner, lines = _Runner(), []
    install._install_extra(sorted(extra.glob("*.deb")), cache, runner, lines.append)
    assert sorted(f.name for f in cache.iterdir()) == ["beispiel-branding_0.1_all.deb", "beispiel-core_1.0_all.deb"]
    (argv,) = runner.calls
    assert argv[:2] == ["apt-get", "install"] and "--force-confold" in " ".join(argv)
    assert argv[-3:] == ["/var/cache/bashclub-install/beispiel-branding_0.1_all.deb",
                         "/var/cache/bashclub-install/beispiel-core_1.0_all.deb", "htop"]
    assert "beispiel-branding, beispiel-core, htop" in lines[0]


def test_debconf_selections_from_defaults_d(tmp_path):
    """defaults.d/*.debconf: Zeilen wie bei debconf-set-selections, alphabetisch,
    ohne Kommentare und Leerzeilen; die *.yaml daneben stören nicht."""
    (tmp_path / "20-b.debconf").write_text("beispiel beispiel/remote boolean false\n")
    (tmp_path / "10-a.debconf").write_text("# Kommentar\n\nbeispiel beispiel/host string 127.0.0.1:8080\n"
                                           "beispiel beispiel/remote seen true\n")
    (tmp_path / "10-a.yaml").write_text("hostname: beispiel\n")
    text, findings = config_mod.debconf(tmp_path)
    assert findings == []
    assert text == ("beispiel beispiel/host string 127.0.0.1:8080\nbeispiel beispiel/remote seen true\n"
                    "beispiel beispiel/remote boolean false\n")


@pytest.mark.parametrize("line,message", [("beispiel beispiel/x", "erwartet"),
                                          ("beispiel beispiel/x bool false", "unbekannter Typ"),
                                          ("beispiel beispiel/x boolean nein", "true oder false")])
def test_debconf_errors(config, disks, tmp_path, line, message):
    """Fehler in *.debconf meldet die Prüfung mit Datei und Zeile, wie bei *.yaml."""
    (tmp_path / "10-kaputt.debconf").write_text(f"# erste Zeile\n{line}\n")
    cfg, findings = config_mod.check(config, disks, defaults_dir=tmp_path)
    assert cfg is None and findings[0].path == "defaults.d/10-kaputt.debconf:2" and message in findings[0].message


def test_without_debconf(tmp_path):
    assert config_mod.debconf(tmp_path) == ("", [])
    assert config_mod.debconf(tmp_path / "fehlt") == ("", [])


def test_debconf_before_extra_packages(tmp_path, monkeypatch):
    """Die Vorbelegungen gehen im Ziel an debconf-set-selections, bevor apt die
    Zusatzpakete installiert (deren postinst fragt debconf schon beim ersten Mal)."""
    extra = tmp_path / "extra"
    extra.mkdir()
    (extra / "beispiel-dienst_1.0_all.deb").write_text("x")
    monkeypatch.setattr(product, "EXTRA_PACKAGES", ["beispiel-upstream"])
    runner, lines = _Runner(), []
    selections = "beispiel-upstream beispiel-upstream/remote boolean false\n"
    install._install_extra(sorted(extra.glob("*.deb")), tmp_path, runner, lines.append, selections)
    assert runner.calls[0] == ["debconf-set-selections"] and runner.inputs[0] == selections
    assert runner.calls[1][:2] == ["apt-get", "install"] and len(runner.calls) == 2
    assert "debconf" in lines[0] and "beispiel-dienst, beispiel-upstream" in lines[1]


def test_no_debconf_call_without_selections(tmp_path, monkeypatch):
    monkeypatch.setattr(product, "EXTRA_PACKAGES", ["htop"])
    runner = _Runner()
    install._install_extra([], tmp_path, runner, print, "")
    assert [argv[0] for argv in runner.calls] == ["apt-get"]


def test_iso_build_copies_debconf():
    """INSTALL_DEFAULTS: *.debconf kommen wie *.yaml auf die ISO."""
    script = (ROOT / "iso/build-in-container.sh").read_text()
    assert "/defaults.d/*.debconf" in script
    assert "*.debconf" in (ROOT / "iso/build.sh").read_text()


def test_no_extra_packages(tmp_path, monkeypatch):
    monkeypatch.setattr(product, "EXTRA_PACKAGES", [])
    runner = _Runner()
    install._install_extra([], tmp_path, runner, print)
    assert runner.calls == []


def test_iso_build_reads_branding_from_product_env():
    """Der ISO-Bau nimmt Splash, Akzentfarbe, Herausgeber, Quellen-Adresse,
    Metapaket und ZBM-Paket aus product.env, nichts davon steht fest im Skript."""
    script = (ROOT / "iso/build-in-container.sh").read_text()
    for fixed in ("#f07d1a", "f07d1a", "/src/iso/branding/splash.svg", '--iso-publisher "bashclub"',
                  "repo.bashclub.org/sources", "bashclub-zfsbootmenu_"):
        assert fixed not in script, fixed
    for variable in ("$ISO_SPLASH", "$accent", "$ISO_PUBLISHER", "$SOURCES_URL", "$BASE_SLUG", "$ZBM_PACKAGE",
                     "extra-packages", "defaults.d"):
        assert variable in script, variable
    tui = (ROOT / "iso/config/includes.chroot/usr/sbin/bashclub-installer-tui").read_text()
    assert "CONSOLE_PALETTE" in tui and "\\033]P02a2c30" not in tui


def test_wizard_suggests_hostname_from_defaults_d(tmp_path, monkeypatch):
    from bashclub_install.wizard import _Wizard
    asked = []

    class UI:
        def ask(self, text, default=""):
            asked.append(default)
            return default

    wizard = _Wizard.__new__(_Wizard)
    wizard.ui, wizard.state = UI(), {}
    monkeypatch.setattr(config_mod, "DEFAULTS_DIR", tmp_path)
    wizard.hostname()
    (tmp_path / "10-produkt.yaml").write_text("hostname: beispiel\n")
    wizard.state = {}
    wizard.hostname()
    assert asked == ["debian", "beispiel"] and wizard.state["hostname"] == "beispiel"


def test_motd_branding_from_branding_sh(tmp_path):
    """Ein Branding-Paket setzt in branding.sh Akzentfarbe, Bildmarke und ob
    der SSH-Kasten erscheint; ohne branding.sh bleibt bashclub OS (Orange, >_)."""
    from bashclub_install.system import BRANDING, motd
    files = motd()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "sshd").write_text("#!/bin/sh\necho 'passwordauthentication yes'\n")
    (bin_dir / "sshd").chmod(0o755)

    def run(name, branding=None):
        script = files[name]
        if branding is not None:
            (tmp_path / "branding.sh").write_text(branding)
            script = script.replace(BRANDING, str(tmp_path / "branding.sh"))
        return subprocess.run(["sh", "-c", script], capture_output=True, text=True,
                              env={"PATH": f"{bin_dir}:/usr/bin:/bin"}).stdout

    plain = run("20-bashclub")
    assert "\033[38;5;208m╭───────╮" in plain and "\033[38;5;208m>\033[0m_" in plain
    assert "bashclub-ssh-keyonly" in run("50-bashclub-ssh")
    branding = ("BRAND_NAME='Beispiel'\nBRAND_ACCENT='38;5;222'\nBRAND_SSH_HINT=no\n"
                "BRAND_LOGO_1='  /^\\\\  ' BRAND_LOGO_2='@R@ ███ ' BRAND_LOGO_3='~~~~~~~'\n")
    out = run("20-bashclub", branding)
    assert "\033[38;5;208m" not in out and "\033[38;5;222m  /^\\" in out
    assert "\033[38;5;222m\033[0m ███ \033[0m   \033[1mBeispiel\033[0m" in out and ">_" not in out
    assert "\033[38;5;222mNetzwerk" in out
    assert run("50-bashclub-ssh", branding) == ""
