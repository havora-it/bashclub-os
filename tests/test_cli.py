import yaml

from bashclub_install.cli import INVALID, OK, main


def test_validate_and_plan(tmp_path, config, disks, capsys):
    path = tmp_path / "install.yaml"
    path.write_text(yaml.safe_dump(config))
    assert main(["validate", str(path)], discover=lambda: disks) == OK
    assert main(["plan", str(path)], discover=lambda: disks) == OK
    out = capsys.readouterr().out
    assert "Trockenlauf" in out and "* Pool rpool: mirror" in out and "zpool create" in out


def test_invalid(tmp_path, config, disks, capsys):
    config["pools"][0]["layout"] = "raidz1"
    path = tmp_path / "install.yaml"
    path.write_text(yaml.safe_dump(config))
    assert main(["plan", str(path)], discover=lambda: disks) == INVALID
    assert "taugt nicht für den Boot-Pool" in capsys.readouterr().err


def test_disks_listing(disks, capsys):
    assert main(["disks"], discover=lambda: disks) == OK
    assert "usb-Stick" in capsys.readouterr().out
