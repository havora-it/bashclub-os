"""Installer: Teile, die ohne chroot und Platten prüfbar sind."""

from bashclub_install import install


class Runner:
    def __init__(self):
        self.calls = []

    def run(self, argv, input=None):
        self.calls.append(list(argv))


def test_new_hostid_is_random_per_installation_and_set_in_module(tmp_path):
    sysfs = tmp_path / "spl_hostid"
    sysfs.write_text("0\n")
    values = iter([0, 0xFFFFFFFF, 0x1A2B3C4D])
    runner = Runner()
    assert install.new_hostid(runner, randbits=lambda bits: next(values), sysfs=sysfs) == 0x1A2B3C4D
    assert runner.calls == [["zgenhostid", "-f", "1a2b3c4d"]]
    assert sysfs.read_text() == f"{0x1A2B3C4D}\n"


def test_new_hostid_without_module(tmp_path):
    runner = Runner()
    install.new_hostid(runner, randbits=lambda bits: 5, sysfs=tmp_path / "fehlt" / "spl_hostid")
    assert runner.calls == [["zgenhostid", "-f", "00000005"]]
