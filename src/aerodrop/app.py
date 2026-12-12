"""A single desktop window and its local streaming service live and exit together."""

from __future__ import annotations

import errno
import socket
import sys
import threading
import time
from contextlib import contextmanager
from collections.abc import Iterator

import uvicorn

from .network import list_interfaces
from .server import create_app
from .settings import Settings
from .transfers import Room


def _listener(host: str, port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if sys.platform == "win32":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            sock.bind((host, port))
        except OSError as exc:
            if not port or exc.errno not in (errno.EADDRINUSE, 10048, 10013):
                raise
            sock.bind((host, 0))
        sock.listen(128)
        return sock
    except BaseException:
        sock.close()
        raise


@contextmanager
def serve_room(room: Room, *, host: str = "0.0.0.0", port: int = 8765) -> Iterator[int]:
    with _listener(host, port) as sock:
        config = uvicorn.Config(create_app(room), host=host, port=sock.getsockname()[1],
                                log_config=None, access_log=False, timeout_graceful_shutdown=5,
                                proxy_headers=False, ws_max_size=4096, ws_max_queue=4,
                                ws_per_message_deflate=False)
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]},
                                  name="AeroDrop LAN", daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 12
            while not server.started:
                if not thread.is_alive() or time.monotonic() >= deadline:
                    raise RuntimeError("本机传输服务未能启动，请检查网络设置。")
                time.sleep(0.025)
            yield sock.getsockname()[1]
        finally:
            room.close()
            server.should_exit = True
            thread.join(8)
            if thread.is_alive():
                server.force_exit = True
                thread.join(2)


def main() -> int:
    try:
        from .desktop import run_desktop

        settings = Settings()
        room = Room(lambda: settings.storage)
        with serve_room(room) as port:
            run_desktop(room, settings, port, list_interfaces())
        return 0
    except Exception as exc:
        message = f"无法启动 AeroDrop。\n{exc}"
        if sys.stderr is not None:
            print(message, file=sys.stderr)
        elif sys.platform == "win32":
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, message, "AeroDrop", 0x10)
        return 1
