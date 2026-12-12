from __future__ import annotations

import json
import socket
from pathlib import Path
from types import SimpleNamespace

import pytest

from aerodrop import network
from aerodrop.settings import Settings, default_storage


def test_windows_prefers_d_and_falls_back_only_when_absent(tmp_path: Path) -> None:
    home, drive = tmp_path / "profile", tmp_path / "driveD"
    assert default_storage(platform="win32", home=home, d_root=drive) == home / "AeroDrop"
    drive.mkdir()
    assert default_storage(platform="win32", home=home, d_root=drive) == drive / "AeroDrop"
    assert default_storage(platform="darwin", home=home, d_root=drive) == home / "AeroDrop"


def test_startup_creates_folder_and_persists_overrides(tmp_path: Path) -> None:
    settings_file = tmp_path / "prefs/settings.json"
    default = tmp_path / "D/AeroDrop"
    first = Settings(settings_file, default=default)
    assert first.storage == default and default.is_dir() and first.theme == "light"
    custom = tmp_path / "收件箱"
    first.set_storage(custom)
    first.set_theme("dark")
    first.set_preferred_ip("192.0.2.42")
    second = Settings(settings_file, default=tmp_path / "other/AeroDrop")
    assert second.storage == custom and custom.is_dir() and second.theme == "dark"
    assert second.preferred_ip == "192.0.2.42"
    bad = tmp_path / "file"
    bad.write_text("untouched")
    with pytest.raises(OSError):
        second.set_storage(bad)
    assert second.storage == custom and bad.read_text() == "untouched"
    for invalid in ("127.0.0.1", "invalid"):
        with pytest.raises(ValueError):
            second.set_preferred_ip(invalid)
    with pytest.raises(ValueError):
        second.set_theme("invalid")
    assert json.loads(settings_file.read_text(encoding="utf-8"))["theme"] == "dark"


def test_fallback_storage_is_recomputed_until_user_chooses(tmp_path: Path) -> None:
    prefs = tmp_path / "settings.json"
    Settings(prefs, default=tmp_path/"fallback").set_theme("dark")
    actual = Settings(prefs, default=tmp_path/"later-D")
    assert actual.storage == tmp_path/"later-D" and actual.storage.is_dir()


def test_adapter_priority_filters_offline_virtual_and_loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    names = {
        "Local": "127.0.0.1", "Ethernet": "192.0.2.88", "Wi-Fi": "198.51.100.9",
        "vEthernet (WSL)": "203.0.113.1", "Ethernet 3": "192.0.2.2",
        "Offline": "198.51.100.4", "AutoIP": "169.254.0.22",
    }
    monkeypatch.setattr(network, "_windows_adapters", lambda: {"ethernet 3": ("Wintun", True)})
    monkeypatch.setattr(network.psutil, "net_if_addrs", lambda: {
        name: [SimpleNamespace(family=socket.AF_INET, address=ip)] for name, ip in names.items()
    })
    monkeypatch.setattr(network.psutil, "net_if_stats", lambda: {
        name: SimpleNamespace(isup=name != "Offline") for name in names
    })
    assert [i.name for i in network.list_interfaces()] == ["Wi-Fi", "Ethernet", "AutoIP"]
    names.clear()
    assert network.list_interfaces() == []
    names["vEthernet (WSL)"] = "203.0.113.1"
    assert network.list_interfaces() == [network.Interface("203.0.113.1", "vEthernet (WSL)", True)]
