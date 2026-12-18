import sys

import pytest

from pulseops.collectors import system
from pulseops.collectors.system import SystemSampler, default_disk_path
from pulseops.config import Settings


def test_samples_this_machine():
    sampler = SystemSampler()
    values = sampler.sample()
    for name in ("cpu.percent", "mem.percent", "disk.percent", "swap.percent", "net.recv_kbps"):
        assert 0 <= values[name], name
    assert 0 < values["mem.percent"] <= 100 and 0 < values["disk.percent"] <= 100


def test_macos_watches_the_data_volume(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(system.os.path, "isdir", lambda p: p == system.MACOS_DATA_VOLUME)
    assert default_disk_path() == "/System/Volumes/Data"


def test_linux_watches_root(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    assert default_disk_path() == "/"


def test_disk_path_can_be_chosen(tmp_path):
    assert SystemSampler(str(tmp_path)).disk_path == str(tmp_path)
    with pytest.raises(ValueError):
        Settings(disk_path=str(tmp_path / "missing")).validate()
