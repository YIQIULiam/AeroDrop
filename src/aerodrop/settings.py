"""Receive directory and small, per-user desktop preferences."""

from __future__ import annotations

import ipaddress
import json
import os
import sys
import tempfile
from pathlib import Path
from threading import RLock


def default_storage(*, platform: str | None = None, home: Path | None = None,
                    d_root: Path | None = None) -> Path:
    if (platform or sys.platform) == "win32":
        drive = d_root if d_root is not None else Path("D:/")
        if drive.is_dir():
            return drive / "AeroDrop"
    return (home or Path.home()) / "AeroDrop"


def _preferences_path() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local")
    elif sys.platform == "darwin":
        base = Path.home() / "Library/Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "AeroDrop" / "settings.json"


class Settings:
    """An upload captures the storage path once, at the beginning of the request."""

    def __init__(self, path: Path | None = None, *, default: Path | None = None) -> None:
        self._path = path or _preferences_path()
        self._default = default if default is not None else default_storage()
        self._lock = RLock()
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            data = {}
        except (ValueError, UnicodeError) as exc:
            raise ValueError(f"无法读取设置，请检查 {self._path}") from exc
        if not isinstance(data, dict):
            raise ValueError(f"设置文件格式错误：{self._path}")
        self._data: dict[str, str] = {
            k: v for k, v in data.items()
            if k in {"storage", "theme", "preferred_ip"} and isinstance(v, str)
        }
        self._prepare(self.storage)

    @staticmethod
    def _prepare(path: Path) -> None:
        if not path.is_absolute():
            raise ValueError("请选择绝对目录。")
        path.mkdir(parents=True, exist_ok=True)
        if not path.is_dir():
            raise NotADirectoryError(str(path))

    @property
    def storage(self) -> Path:
        with self._lock:
            return Path(self._data["storage"]) if self._data.get("storage") else self._default

    @property
    def theme(self) -> str:
        with self._lock:
            return "dark" if self._data.get("theme") == "dark" else "light"

    @property
    def preferred_ip(self) -> str:
        with self._lock:
            return self._data.get("preferred_ip", "")

    def _save(self, key: str, value: str) -> None:
        with self._lock:
            if self._data.get(key) == value:
                return
            updated = {**self._data, key: value}
            self._path.parent.mkdir(parents=True, exist_ok=True)
            temp: Path | None = None
            try:
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", delete=False,
                                                 dir=self._path.parent, prefix=".aerodrop-") as fp:
                    temp = Path(fp.name)
                    json.dump(updated, fp, ensure_ascii=False, indent=2)
                    fp.flush()
                    os.fsync(fp.fileno())
                os.replace(temp, self._path)
                self._data = updated
            finally:
                if temp is not None:
                    temp.unlink(missing_ok=True)

    def set_storage(self, path: Path) -> None:
        folder = Path(path).expanduser()
        self._prepare(folder)
        with tempfile.TemporaryFile(dir=folder):
            pass
        self._save("storage", str(folder.resolve()))

    def set_theme(self, theme: str) -> None:
        if theme not in ("light", "dark"):
            raise ValueError("请选择浅色或深色。")
        self._save("theme", theme)

    def set_preferred_ip(self, ip: str) -> None:
        address = ipaddress.IPv4Address(ip)
        if address.is_multicast or address.is_loopback or address.is_unspecified:
            raise ValueError("请选择局域网 IPv4 地址。")
        self._save("preferred_ip", str(address))
