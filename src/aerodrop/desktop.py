"""Local-only WebView2 window and its narrow, capability-gated native bridge."""

from __future__ import annotations

import base64
import hmac
import http.client
import io
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from http.cookies import SimpleCookie
from importlib.resources import files
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .network import Interface, list_interfaces
from .settings import Settings
from .transfers import Room

if TYPE_CHECKING:
    from webview.window import Window


def _qr(uri: str) -> str:
    import qrcode

    qr = qrcode.QRCode(box_size=8, border=4, error_correction=qrcode.constants.ERROR_CORRECT_M)
    qr.add_data(uri)
    qr.make(fit=True)
    output = io.BytesIO()
    qr.make_image(fill_color="#101b2c", back_color="white").save(output, format="PNG")
    return "data:image/png;base64," + base64.b64encode(output.getvalue()).decode("ascii")


def _document(capability: str, theme: str) -> str:
    assets = files("aerodrop").joinpath("assets")
    doc = assets.joinpath("desktop.html").read_text("utf-8")
    style = assets.joinpath("desktop.css").read_text("utf-8")
    js = assets.joinpath("desktop.js").read_text("utf-8")
    nonce = secrets.token_urlsafe(24)
    # pywebview builds method proxies with Function(). No remote resources or frames.
    policy = (f"default-src 'none'; script-src 'nonce-{nonce}' 'unsafe-eval'; "
              "style-src 'unsafe-inline'; img-src data:; connect-src 'none'; "
              "form-action 'none'; base-uri 'none'; frame-src 'none'; object-src 'none'")
    doc = doc.replace("<!--policy-->", f'<meta http-equiv="Content-Security-Policy" content="{policy}">')
    if theme == "dark":
        doc = doc.replace('data-theme="light"', 'data-theme="dark"', 1)
    doc = doc.replace('<link rel="stylesheet" href="desktop.css">', f"<style>{style}</style>")
    js = js.replace('"__NATIVE_CAPABILITY__"', json.dumps(capability))
    return doc.replace('<script src="desktop.js"></script>', f'<script nonce="{nonce}">{js}</script>')


def _clipboard(value: str | None, hwnd: int = 0) -> str:
    if sys.platform == "win32":
        import pywintypes
        import win32clipboard as clipboard

        for attempt in range(4):
            try:
                clipboard.OpenClipboard(hwnd)
                break
            except pywintypes.error:
                if attempt == 3:
                    raise OSError("剪贴板正在被其他程序使用，请稍后重试。") from None
                time.sleep(0.05)
        try:
            if value is not None:
                clipboard.EmptyClipboard()
                clipboard.SetClipboardText(value, clipboard.CF_UNICODETEXT)
                return value
            if not clipboard.IsClipboardFormatAvailable(clipboard.CF_UNICODETEXT):
                return ""
            return str(clipboard.GetClipboardData(clipboard.CF_UNICODETEXT))
        finally:
            clipboard.CloseClipboard()
    if sys.platform == "darwin":
        if value is None:
            return subprocess.check_output(["/usr/bin/pbpaste"]).decode("utf-8")
        subprocess.run(["/usr/bin/pbcopy"], input=value.encode("utf-8"), check=True)
        return value
    raise OSError("此平台无法访问系统剪贴板。")


def _open_folder(path: Path) -> None:
    if not path.is_dir():
        raise FileNotFoundError("该文件夹已经移动或不存在。")
    if sys.platform == "win32":
        os.startfile(str(path))
    elif sys.platform == "darwin":
        subprocess.Popen(["/usr/bin/open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


class _Loopback:
    """Desktop events use the same authenticated WebSocket as the phone feed."""

    def __init__(self, port: int, token: str, emit: Callable[[str, Any], None]) -> None:
        self.port = port
        self._token = token
        self._emit = emit
        self._cookie = ""
        self._lock = threading.Lock()
        self._stopped = threading.Event()
        self._worker: threading.Thread | None = None

    def _pair(self) -> str:
        with self._lock:
            if self._cookie:
                return self._cookie
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
            try:
                conn.request("POST", "/api/pair", json.dumps({"token": self._token}),
                             {"Content-Type": "application/json"})
                response = conn.getresponse()
                cookies = SimpleCookie()
                cookies.load(response.getheader("Set-Cookie") or "")
                if not 200 <= response.status < 300 or not cookies:
                    raise OSError("无法连接本地传输服务。")
                self._cookie = "; ".join(m.OutputString(attrs=[]) for m in cookies.values())
                return self._cookie
            finally:
                conn.close()

    def thumbnail(self, key: str) -> str:
        if re.fullmatch(r"[0-9a-f]{32}", key) is None:
            raise ValueError("文件编号无效。")
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=8)
        try:
            conn.request("GET", f"/api/files/{key}/thumbnail", headers={"Cookie": self._pair()})
            response = conn.getresponse()
            if response.status != 200 or response.getheader("Content-Type") != "image/jpeg":
                return ""
            maximum = 192 * 1024
            data = response.read(maximum + 1)
            if not 0 < len(data) <= maximum:
                return ""
            return "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii")
        finally:
            conn.close()

    def start(self) -> None:
        if self._worker is None:
            self._worker = threading.Thread(target=self._listen, name="AeroDrop-events", daemon=True)
            self._worker.start()

    def stop(self) -> None:
        self._stopped.set()

    def _listen(self) -> None:
        from websockets.exceptions import WebSocketException
        from websockets.sync.client import connect

        while not self._stopped.is_set():
            try:
                url = f"ws://127.0.0.1:{self.port}/ws"
                # Room limits metadata and text at the producer. This loopback socket
                # carries only those events, including the complete session snapshot.
                with connect(url, origin=f"http://127.0.0.1:{self.port}", proxy=None,
                             additional_headers={"Cookie": self._pair()},
                             open_timeout=3, close_timeout=1, max_size=None) as ws:
                    self._emit("aero:connected", True)
                    while not self._stopped.is_set():
                        try:
                            frame = ws.recv(timeout=0.5)
                        except TimeoutError:
                            continue
                        self._emit("aero:room", json.loads(frame))
            except (OSError, ValueError, WebSocketException, http.client.HTTPException):
                if not self._stopped.is_set():
                    self._emit("aero:connected", False)
                    with self._lock:
                        self._cookie = ""
                    self._stopped.wait(1)


class DesktopBridge:
    """Only the listed methods are exposed; OS paths originate from native inputs."""

    def __init__(self, room: Room, settings: Settings, port: int, interfaces: Sequence[Interface],
                 *, capability: str, choose: Callable[[str], Sequence[str]],
                 image: Callable[[str], str], clipboard: Callable[[str | None], str],
                 open_folder: Callable[[Path], None] = _open_folder) -> None:
        self._room, self._settings, self._port = room, settings, port
        self._capability, self._choose, self._image = capability, choose, image
        self._clipboard, self._open_folder = clipboard, open_folder
        self._interfaces = list(interfaces)
        self._ip = self._resolve_ip()

    def _auth(self, key: str) -> None:
        if not isinstance(key, str) or not key.isascii() or not hmac.compare_digest(key, self._capability):
            raise PermissionError("此操作仅可在本机窗口内使用。")

    def _resolve_ip(self) -> str:
        ips = [i.ip for i in self._interfaces]
        return self._settings.preferred_ip if self._settings.preferred_ip in ips else next(iter(ips), "")

    def _url(self) -> str:
        return f"http://{self._ip}:{self._port}" if self._ip else ""

    def _link(self) -> str:
        return self._url() + "/#token=" + self._room.token

    def _connection(self) -> dict[str, Any]:
        usable = bool(self._ip and not self._ip.startswith("127."))
        return {"ip": self._ip, "url": self._url(), "qr": _qr(self._link()) if usable else "",
                "interfaces": [{"ip": i.ip, "name": i.name, "virtual": i.virtual} for i in self._interfaces]}

    def bootstrap(self, key: str) -> dict[str, Any]:
        self._auth(key)
        return {"connection": self._connection(), "room": self._room.snapshot(),
                "storage": str(self._settings.storage), "theme": self._settings.theme}

    def select_ip(self, key: str, ip: str) -> dict[str, Any]:
        self._auth(key)
        if ip not in [i.ip for i in self._interfaces]:
            raise ValueError("该网络接口不可用，请刷新后重试。")
        self._settings.set_preferred_ip(ip)
        self._ip = ip
        return self._connection()

    def refresh_network(self, key: str) -> dict[str, Any]:
        self._auth(key)
        self._interfaces = list_interfaces()
        self._ip = self._resolve_ip()
        return self._connection()

    def copy_link(self, key: str) -> None:
        self._auth(key)
        if not self._ip or self._ip.startswith("127."):
            raise ValueError("请先连接局域网。")
        self._clipboard(self._link())

    def set_theme(self, key: str, theme: str) -> None:
        self._auth(key)
        self._settings.set_theme(theme)

    def choose_storage(self, key: str) -> str:
        self._auth(key)
        paths = self._choose("storage")
        if paths:
            self._settings.set_storage(Path(paths[0]))
        return str(self._settings.storage)

    def open_storage(self, key: str) -> None:
        self._auth(key)
        self._open_folder(self._settings.storage)

    def pick(self, key: str, kind: str) -> int:
        self._auth(key)
        if kind not in {"files", "folder"}:
            raise ValueError("请选择文件或文件夹。")
        paths = self._choose(kind)
        return self._publish([Path(p) for p in paths]) if paths else 0

    def _publish(self, paths: list[Path]) -> int:
        return len(self._room.publish(paths))

    def send_text(self, key: str, text: str) -> None:
        self._auth(key)
        self._room.send_text(text, "pc")

    def paste_send(self, key: str) -> None:
        self._auth(key)
        value = self._clipboard(None)
        if not value.strip():
            raise ValueError("剪贴板中没有可发送的文字。")
        self._room.send_text(value, "pc")

    def copy_text(self, key: str, item_id: str) -> None:
        self._auth(key)
        for row in self._room.snapshot()["records"]:
            if row["id"] == item_id and row["kind"] == "text":
                self._clipboard(row["text"])
                return
        raise ValueError("这条文字已移除。")

    def thumbnail(self, key: str, item_id: str) -> str:
        self._auth(key)
        return self._image(item_id)

    def reveal(self, key: str, item_id: str) -> None:
        self._auth(key)
        path = self._room.location(item_id)
        if path is None:
            raise ValueError("尚未生成可打开的位置。")
        self._open_folder(path.parent)

    def dismiss(self, key: str, item_id: str) -> None:
        self._auth(key)
        self._room.dismiss(item_id)


def _native_paths(objects: Iterable[Any]) -> list[Path]:
    # Actual CoreWebView2File objects from the OS. Never deserialize a path from JS.
    found: list[Path] = []
    for item in objects:
        raw = getattr(item, "Path", None)
        if isinstance(raw, str) and raw and Path(raw).is_absolute():
            found.append(Path(raw))
    return found


def _install_drop(window: Window, bridge: DesktopBridge, emit: Callable[[str, Any], None]) -> None:
    """Register WebView2's additional-object file handles, including directories."""
    if sys.platform != "win32":
        return
    from System import Action

    def install() -> None:
        core = window.native.browser.webview.CoreWebView2

        def navigate(sender: Any, args: Any) -> None:
            if args.Uri != "about:blank":
                args.Cancel = True

        def receive(sender: Any, args: Any) -> None:
            if args.get_Source() != "about:blank" or args.get_WebMessageAsJson() != '"FilesDropped"':
                return
            native = args.get_AdditionalObjects()
            paths = _native_paths(native) if native is not None else []

            def publish() -> None:
                try:
                    if not paths:
                        raise ValueError("没有可读取的文件，请使用文件选择按钮。")
                    count = bridge._publish(paths)
                    emit("aero:notice", f"已共享 {count} 个文件。" if count else "文件夹中没有可共享的文件。")
                except (OSError, ValueError, RuntimeError) as exc:
                    emit("aero:notice", str(exc))

            threading.Thread(target=publish, daemon=True).start()

        core.NavigationStarting += navigate
        core.WebMessageReceived += receive

    window.native.Invoke(Action(install))


def run_desktop(room: Room, settings: Settings, port: int, interfaces: list[Interface]) -> None:
    import webview

    key = secrets.token_urlsafe(32)
    webview.settings["ALLOW_FILE_URLS"] = False
    window = webview.create_window("AeroDrop", html=_document(key, settings.theme),
                                   width=980, height=680, min_size=(740, 520),
                                   background_color="#1C1C1E" if settings.theme == "dark" else "#F5F5F7",
                                   text_select=True)
    if window is None:
        raise RuntimeError("无法打开 AeroDrop 窗口。")
    closed = threading.Event()

    def emit(event: str, detail: Any) -> None:
        if not closed.is_set():
            try:
                window.run_js(f"window.dispatchEvent(new CustomEvent({json.dumps(event)},"
                              f"{{detail:{json.dumps(detail, ensure_ascii=True)}}}));")
            except Exception:
                if not closed.is_set():
                    raise

    stream = _Loopback(port, room.desktop_token, emit)

    def choose(kind: str) -> Sequence[str]:
        dialog = webview.FileDialog.OPEN if kind == "files" else webview.FileDialog.FOLDER
        return window.create_file_dialog(dialog, allow_multiple=kind == "files",
                                         directory=str(settings.storage) if kind == "storage" else "") or ()

    def clipboard(value: str | None) -> str:
        hwnd = window.native.Handle.ToInt64() if window.native is not None and sys.platform == "win32" else 0
        return _clipboard(value, hwnd)

    api = DesktopBridge(room, settings, port, interfaces, capability=key, choose=choose,
                        image=stream.thumbnail, clipboard=clipboard)
    window.expose(api.bootstrap, api.select_ip, api.refresh_network, api.copy_link, api.set_theme,
                  api.choose_storage, api.open_storage, api.pick, api.send_text, api.paste_send,
                  api.copy_text, api.thumbnail, api.reveal, api.dismiss)

    def loaded() -> None:
        stream.start()
        try:
            _install_drop(window, api, emit)
        except Exception:
            emit("aero:notice", "系统拖放不可用，可点击选择文件或文件夹。")

    def closing() -> None:
        closed.set()
        stream.stop()

    window.events.loaded += loaded
    window.events.closed += closing
    try:
        webview.start(gui="edgechromium" if sys.platform == "win32" else None, private_mode=True)
    finally:
        closing()
