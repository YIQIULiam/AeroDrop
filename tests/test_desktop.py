from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from aerodrop import desktop
from aerodrop.desktop import DesktopBridge, _document, _Loopback, _native_paths
from aerodrop.network import Interface
from aerodrop.settings import Settings
from aerodrop.transfers import Room


class Harness:
    def __init__(self, root: Path) -> None:
        self.settings = Settings(root / "prefs.json", default=root / "received")
        self.room = Room(lambda: self.settings.storage)
        self.choose = MagicMock(return_value=[])
        self.copy = MagicMock(return_value="剪贴板文本")
        self.open_folder = MagicMock()
        self.image = MagicMock(return_value="data:image/jpeg;base64,dG9rZW4=")
        self.adapters = [Interface("192.0.2.9", "Wi-Fi"), Interface("198.51.100.11", "LAN")]
        self.api = DesktopBridge(
            self.room, self.settings, 8765, self.adapters, capability="local-window",
            choose=self.choose, image=self.image, clipboard=self.copy, open_folder=self.open_folder,
        )
        self.key = "local-window"


@pytest.fixture
def gui(tmp_path: Path) -> Harness:
    return Harness(tmp_path)


def test_document_contains_only_packaged_assets_and_private_bridge() -> None:
    html = _document("window-capability", "dark")
    assert 'data-theme="dark"' in html
    assert 'const key = "window-capability"' in html
    assert '<script nonce="' in html and "connect-src 'none'" in html
    assert "frame-src 'none'" in html and 'src="desktop.js"' not in html
    assert "https://" not in html and "__NATIVE_CAPABILITY__" not in html


@pytest.mark.parametrize("capability", ["", "wrong", "中文", None])
def test_unauthenticated_bridge_cannot_access_desktop(gui: Harness, capability: str | None) -> None:
    with pytest.raises(PermissionError):
        gui.api.choose_storage(capability)  # type: ignore[arg-type]
    with pytest.raises(PermissionError):
        gui.api.paste_send(capability)  # type: ignore[arg-type]
    gui.choose.assert_not_called()
    gui.copy.assert_not_called()


def test_pairing_qr_and_selected_ip(gui: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    state = gui.api.bootstrap(gui.key)
    assert state["room"] == {"records": [], "peers": 0}
    assert state["connection"]["url"] == "http://192.0.2.9:8765"
    assert state["connection"]["qr"].startswith("data:image/png;base64,iVBOR")
    conn = gui.api.select_ip(gui.key, gui.adapters[1].ip)
    assert conn["ip"] == gui.settings.preferred_ip == gui.adapters[1].ip
    gui.api.copy_link(gui.key)
    gui.copy.assert_called_once_with("http://198.51.100.11:8765/#token=" + gui.room.token)
    with pytest.raises(ValueError):
        gui.api.select_ip(gui.key, "203.0.113.8")
    monkeypatch.setattr(desktop, "list_interfaces", lambda: [])
    assert not gui.api.refresh_network(gui.key)["qr"]
    with pytest.raises(ValueError):
        gui.api.copy_link(gui.key)


def test_native_picker_recurses_directory_and_dismiss_preserves_file(gui: Harness, tmp_path: Path) -> None:
    folder = tmp_path / "相册"
    nested = folder / "下一层"
    nested.mkdir(parents=True)
    first, second = folder / "旅行.png", nested / "清单.txt"
    first.write_bytes(b"photo")
    second.write_text("旅行", encoding="utf-8")
    gui.choose.return_value = [str(folder)]
    assert gui.api.pick(gui.key, "folder") == 2
    gui.choose.assert_called_once_with("folder")
    rows = gui.room.snapshot()["records"]
    row = next(r for r in rows if r["name"] == second.name)
    assert row["relative_path"] == "相册/下一层/清单.txt"
    gui.api.reveal(gui.key, row["id"])
    gui.open_folder.assert_called_once_with(nested)
    gui.api.dismiss(gui.key, row["id"])
    assert second.is_file()
    with pytest.raises(ValueError):
        gui.api.reveal(gui.key, row["id"])
    gui.choose.return_value = []
    assert gui.api.pick(gui.key, "files") == 0
    with pytest.raises(ValueError):
        gui.api.pick(gui.key, str(folder))


def test_clipboard_is_accessed_only_on_paste_and_copy(gui: Harness) -> None:
    gui.api.send_text(gui.key, "from desktop")
    gui.copy.assert_not_called()
    gui.api.paste_send(gui.key)
    row = gui.room.snapshot()["records"][0]
    assert row["source"] == "pc" and row["text"] == "剪贴板文本"
    gui.api.copy_text(gui.key, row["id"])
    gui.copy.assert_called_with("剪贴板文本")
    gui.copy.return_value = ""
    with pytest.raises(ValueError):
        gui.api.paste_send(gui.key)
    with pytest.raises(ValueError):
        gui.api.copy_text(gui.key, "not-a-record")


def test_preferences_and_cancelled_storage_picker(gui: Harness, tmp_path: Path) -> None:
    initial = gui.settings.storage
    assert gui.api.choose_storage(gui.key) == str(initial)
    target = tmp_path / "Incoming"
    gui.choose.return_value = [str(target)]
    assert gui.api.choose_storage(gui.key) == str(target)
    gui.api.open_storage(gui.key)
    gui.open_folder.assert_called_once_with(target)
    gui.api.set_theme(gui.key, "dark")
    assert gui.api.bootstrap(gui.key)["theme"] == "dark"


def test_dropped_paths_only_come_from_os_objects(tmp_path: Path) -> None:
    file, folder = tmp_path / "image.png", tmp_path / "子目录"
    files = [str(file), {"Path": str(file)}, SimpleNamespace(Path="relative.txt"),
             SimpleNamespace(Path=str(file)), SimpleNamespace(Path=str(folder))]
    assert _native_paths(files) == [file, folder]


@pytest.mark.parametrize("mime,size,ok", [
    ("image/jpeg", 512, True), ("image/jpeg", 192 * 1024 + 1, False),
    ("text/html", 128, False), ("image/jpeg", 0, False),
])
def test_local_thumbnail_is_bounded_and_typed(monkeypatch: pytest.MonkeyPatch, mime: str,
                                             size: int, ok: bool) -> None:
    loop = _Loopback(8765, "private", lambda *_: None)
    connection, response = MagicMock(), MagicMock()
    connection.getresponse.return_value = response
    response.getheader.return_value = mime
    response.status = 200
    response.read.return_value = b"x" * size
    monkeypatch.setattr(desktop.http.client, "HTTPConnection", lambda *a, **kw: connection)
    monkeypatch.setattr(loop, "_pair", lambda: "session=desktop")
    item_id = "f" * 32
    assert bool(loop.thumbnail(item_id)) == ok
    if mime == "image/jpeg":
        response.read.assert_called_once_with(192 * 1024 + 1)
    connection.close.assert_called_once()
    with pytest.raises(ValueError):
        loop.thumbnail("../../private")
