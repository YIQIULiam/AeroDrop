"""In-memory sharing room, file identities, bounded event delivery and atomic uploads."""

from __future__ import annotations

import asyncio
import os
import re
import secrets
import stat
import threading
import time
from collections import Counter, deque
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, BinaryIO, Literal
from uuid import uuid4

Source = Literal["phone", "pc"]
Payload = dict[str, Any]
CHUNK = 1024 * 1024
MAX_TEXT = 65536
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".heic", ".heif", ".avif"}


class TransferError(ValueError):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def _fits_name(name: str) -> bool:
    return len(name.encode("utf-16-le")) <= 510 and (os.name == "nt" or len(os.fsencode(name)) <= 255)


def safe_name(name: str) -> str:
    if not name or name in (".", "..") or re.search(r'[\\/:*?"<>|\x00-\x1f\x7f]', name):
        raise TransferError("文件名无效，不能包含路径或系统保留字符。")
    stem = name.split(".", 1)[0].rstrip(" ")
    if name.rstrip(". ") != name or re.fullmatch(
        r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³])", stem, re.I
    ):
        raise TransferError("系统保留的文件名。")
    if not _fits_name(name):
        raise TransferError("文件名过长。")
    return name


def _candidate(name: str, index: int) -> str:
    if index == 0:
        return name
    stem, ext = os.path.splitext(name)
    suffix = f" ({index})"
    while not _fits_name(stem + suffix + ext):
        if len(stem) > 1:
            stem = stem[:-1]
        else:
            ext = ext[:-1]
    return stem + suffix + ext


def _plain(path: Path, *, allow_missing: bool = False) -> bool:
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            if allow_missing:
                continue
            raise
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            return False
    return True


def _identity(s: os.stat_result) -> tuple[int, int, int, int]:
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns


@dataclass
class Entry:
    name: str
    source: Source
    kind: Literal["file", "text"]
    size: int
    id: str = field(default_factory=lambda: uuid4().hex)
    created: int = field(default_factory=lambda: time.time_ns() // 1_000_000)
    relative_path: str = ""
    text: str = ""
    status: str = "ready"
    done: int = 0
    speed: float = 0
    upload_id: str = ""
    path: Path | None = None
    identity: tuple[int, int, int, int] | None = None
    download: Payload | None = None
    downloads: dict[str, Payload] = field(default_factory=dict)

    def matches(self, info: os.stat_result) -> bool:
        return stat.S_ISREG(info.st_mode) and self.identity == _identity(info)

    def wire(self) -> Payload:
        file = self.kind == "file" and self.status == "ready"
        base = f"/api/files/{self.id}"
        return {
            "id": self.id, "created": self.created, "kind": self.kind, "source": self.source,
            "name": self.name, "relative_path": self.relative_path, "text": self.text,
            "size": self.size, "done": self.done, "speed": self.speed, "status": self.status,
            "upload_id": self.upload_id, "download": self.download,
            "download_url": base + "/download" if file else None,
            "thumbnail_url": base + "/thumbnail" if file and Path(self.name).suffix.lower() in IMAGE_SUFFIXES else None,
        }


@dataclass
class Upload:
    entry: Entry
    part: Path
    writer: BinaryIO
    file_id: tuple[int, int]
    started: float = field(default_factory=time.monotonic)
    written: int = 0
    sampled: float = field(default_factory=time.monotonic)
    sampled_bytes: int = 0

    def staging_stat(self) -> os.stat_result:
        if _plain(self.part):
            info = self.part.stat()
            if (info.st_dev, info.st_ino) == self.file_id:
                return info
        raise TransferError("接收中的临时文件或目录已变化。", 409)


@dataclass(eq=False)
class Subscriber:
    loop: asyncio.AbstractEventLoop
    peer: str | None
    cursor: int = 0
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    scheduled: bool = False


class Room:
    """One process-local room. The GUI and the ASGI event loop may use different threads."""

    def __init__(self, storage: Callable[[], Path], *, max_records: int = 4096) -> None:
        self.token = secrets.token_urlsafe(32)
        self.desktop_token = secrets.token_urlsafe(32)
        self._storage = storage
        self._max = max_records
        self._entries: dict[str, Entry] = {}
        self._lock = threading.RLock()
        self._closed = False
        self._seq = 0
        self._events: deque[tuple[int, Payload]] = deque(maxlen=256)
        self._subs: set[Subscriber] = set()
        self._peers: Counter[str] = Counter()
        self._sessions: dict[str, Source] = {}
        self._uploads = 0
        self._downloads = 0
        self._text_bytes = 0

    def check(self) -> None:
        if self._closed:
            raise TransferError("这次分享已结束。", 410)

    def _space(self, count: int = 1) -> None:
        self.check()
        if len(self._entries) + count > self._max:
            raise TransferError("本次分享记录已满，请先在电脑移除旧记录。", 409)

    def pair(self, token: str, local: bool, existing: str | None) -> str:
        with self._lock:
            self.check()
            if not isinstance(token, str) or not token.isascii():
                raise TransferError("配对码无效，请重新扫码。", 403)
            role: Source
            if local and secrets.compare_digest(token, self.desktop_token):
                role = "pc"
            elif secrets.compare_digest(token, self.token):
                role = "phone"
            else:
                raise TransferError("配对码无效，请重新扫码。", 403)
            if existing and self._sessions.get(existing) == role:
                return existing
            if len(self._sessions) >= 1024:
                raise TransferError("会话数量已满，请在电脑重新打开 AeroDrop。", 429)
            key = secrets.token_urlsafe(32)
            self._sessions[key] = role
            return key

    def role(self, session: str | None, local: bool) -> Source:
        with self._lock:
            self.check()
            role = self._sessions.get(session or "")
            if not role or role == "pc" and not local:
                raise TransferError("请扫描电脑上的二维码连接。", 401)
            return role

    def snapshot(self) -> Payload:
        with self._lock:
            return {"records": [e.wire() for e in reversed(self._entries.values())], "peers": len(self._peers)}

    def _emit(self, event: Payload) -> None:
        self._seq += 1
        self._events.append((self._seq, event))
        for sub in self._subs:
            if not sub.scheduled and not sub.loop.is_closed():
                sub.scheduled = True
                sub.loop.call_soon_threadsafe(sub.wake.set)

    def _update(self, entry: Entry) -> None:
        self._emit({"type": "upsert", "record": entry.wire()})

    def subscribe(self, peer: str | None) -> tuple[Subscriber, Payload]:
        with self._lock:
            self.check()
            if len(self._subs) >= 128:
                raise TransferError("同时连接的页面过多。", 429)
            sub = Subscriber(asyncio.get_running_loop(), peer)
            if peer:
                self._peers[peer] += 1
                self._emit({"type": "peers", "peers": len(self._peers)})
            sub.cursor = self._seq
            self._subs.add(sub)
            return sub, {"type": "snapshot", **self.snapshot()}

    def changes(self, sub: Subscriber) -> list[Payload]:
        with self._lock:
            self.check()
            sub.wake.clear()
            sub.scheduled = False
            if self._events and sub.cursor < self._events[0][0] - 1:
                updates = [{"type": "snapshot", **self.snapshot()}]
            else:
                updates = [e for seq, e in self._events if seq > sub.cursor]
            sub.cursor = self._seq
            return updates

    def unsubscribe(self, sub: Subscriber) -> None:
        with self._lock:
            if sub not in self._subs:
                return
            self._subs.remove(sub)
            if sub.peer:
                self._peers.subtract([sub.peer])
                if self._peers[sub.peer] == 0:
                    del self._peers[sub.peer]
                self._emit({"type": "peers", "peers": len(self._peers)})

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._sessions.clear()
            self._emit({"type": "closed"})

    def send_text(self, text: str, source: Source = "pc") -> Payload:
        if not isinstance(text, str) or not text.strip():
            raise TransferError("请输入文字，每条最多 64 KiB。")
        size = len(text.encode("utf-8"))
        if size > MAX_TEXT:
            raise TransferError("请输入文字，每条最多 64 KiB。")
        entry = Entry("文字", source, "text", size, text=text)
        with self._lock:
            self._space()
            if self._text_bytes + size > 8 * CHUNK:
                raise TransferError("本次文字分享已满，请先在电脑移除旧记录。", 409)
            self._text_bytes += size
            self._entries[entry.id] = entry
            self._update(entry)
            return entry.wire()

    @staticmethod
    def _files(path: Path) -> Iterator[tuple[Path, str]]:
        if not _plain(path):
            raise TransferError("无法分享符号链接或联接点。")
        if path.is_file():
            yield path, path.name
        elif path.is_dir():
            # Check lstat on every child before deciding to descend (includes Win32 junctions).
            directories = [path]
            while directories:
                current = directories.pop()
                if not _plain(current):
                    continue
                with os.scandir(current) as children:
                    for child in children:
                        p = Path(child.path)
                        s = child.stat(follow_symlinks=False)
                        if stat.S_ISLNK(s.st_mode) or getattr(s, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                            continue
                        if stat.S_ISDIR(s.st_mode):
                            directories.append(p)
                        elif stat.S_ISREG(s.st_mode):
                            yield p, p.relative_to(path.parent).as_posix()
        else:
            raise TransferError("请选择普通文件或文件夹。")

    def publish(self, paths: Sequence[Path]) -> list[Payload]:
        pending: dict[Path, Entry] = {}
        for chosen in paths:
            for path, relative in self._files(Path(chosen).absolute()):
                if path in pending:
                    continue
                s = path.stat()
                pending[path] = Entry(path.name, "pc", "file", s.st_size, done=s.st_size,
                                      relative_path=relative, path=path, identity=_identity(s))
                if len(pending) > self._max:
                    raise TransferError("此次分享的文件数超出记录容量。", 409)
        if not pending:
            raise TransferError("此选择中没有可分享的普通文件。")
        with self._lock:
            self._space(len(pending))
            for entry in pending.values():
                self._entries[entry.id] = entry
                self._update(entry)
            return [e.wire() for e in pending.values()]

    def begin(self, name: str, size: int, upload_id: str, source: Source) -> Upload:
        safe_name(name)
        if size < 0 or size > (1 << 63) - 1:
            raise TransferError("文件大小无效。")
        with self._lock:
            self._space()
            if self._uploads >= 12:
                raise TransferError("正在上传的文件过多，请稍后重试。", 429)
            folder = self._storage().absolute() / date.today().isoformat()
            if not _plain(folder, allow_missing=True):
                raise TransferError("接收目录包含链接，请更换保存位置。", 409)
            folder.mkdir(parents=True, exist_ok=True)
            if not _plain(folder):
                raise TransferError("接收目录包含链接，请更换保存位置。", 409)
            e = Entry(name, source, "file", size, status="uploading", upload_id=upload_id)
            staging = folder / f".aerodrop-{e.id}.part"
            writer = staging.open("xb")
            info = os.fstat(writer.fileno())
            self._entries[e.id] = e
            self._uploads += 1
            self._update(e)
            return Upload(e, staging, writer, (info.st_dev, info.st_ino))

    def progress(self, job: Upload) -> None:
        now = time.monotonic()
        with self._lock:
            self.check()
            if now - job.sampled < 0.25:
                return
            job.entry.done = job.written
            job.entry.speed = (job.written - job.sampled_bytes) / (now - job.sampled)
            job.sampled = now
            job.sampled_bytes = job.written
            self._update(job.entry)

    def finish(self, job: Upload) -> Payload:
        job.writer.close()
        if job.written != job.entry.size:
            raise TransferError("实际接收的字节数与文件大小不符。")
        with self._lock:
            self.check()
            identity = _identity(job.staging_stat())
            if identity[2] != job.written:
                raise TransferError("接收中的文件大小已变化。", 409)
            e = job.entry
            number = 0
            while True:
                name = _candidate(e.name, number)
                target = job.part.with_name(name)
                try:
                    if os.name == "nt":
                        os.rename(job.part, target)  # exclusive on Windows, including FAT/exFAT
                    else:
                        os.link(job.part, target)    # exclusive atomic publication on POSIX
                        job.part.unlink()
                    break
                except FileExistsError:
                    number += 1
                except PermissionError:
                    if os.name != "nt" or not target.exists():
                        raise
                    number += 1
            e.name, e.path, e.identity = target.name, target, identity
            e.status, e.done = "ready", job.written
            e.speed = e.done / max(0.001, time.monotonic() - job.started)
            self._uploads -= 1
            self._update(e)
            return e.wire()

    def abort(self, job: Upload) -> None:
        try:
            job.writer.close()
        finally:
            try:
                try:
                    job.staging_stat()
                except (FileNotFoundError, TransferError):
                    pass
                else:
                    job.part.unlink()
            finally:
                with self._lock:
                    if job.entry.status == "uploading" and self._entries.pop(job.entry.id, None):
                        self._uploads -= 1
                        self._emit({"type": "remove", "id": job.entry.id})

    def _entry(self, item_id: str) -> Entry:
        self.check()
        e = self._entries.get(item_id)
        if e is None:
            raise TransferError("这条分享已移除。", 404)
        return e

    def location(self, item_id: str) -> Path | None:
        with self._lock:
            return self._entry(item_id).path

    def dismiss(self, item_id: str) -> bool:
        with self._lock:
            e = self._entry(item_id)
            if e.status != "ready" or e.downloads:
                raise TransferError("传输进行中，请在完成后移除。", 409)
            del self._entries[item_id]
            if e.kind == "text":
                self._text_bytes -= e.size
            self._emit({"type": "remove", "id": item_id})
            return True

    def open_file(self, item_id: str) -> tuple[Entry, BinaryIO]:
        with self._lock:
            e = self._entry(item_id)
            path = e.path
            if not path or e.status != "ready":
                raise TransferError("文件尚不可用。", 404)
        try:
            if not _plain(path):
                raise TransferError("源文件已变化，请重新分享。", 409)
            flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            f = os.fdopen(os.open(path, flags), "rb")
        except (OSError, ValueError) as err:
            if isinstance(err, TransferError):
                raise
            raise TransferError("源文件已移动或无法读取。", 410) from err
        s = os.fstat(f.fileno())
        if not e.matches(s):
            f.close()
            raise TransferError("源文件已变化，请重新分享。", 409)
        return e, f

    def downloading(self, e: Entry, stream: str, done: int, total: int, speed: float, active: bool) -> None:
        with self._lock:
            state = {"active": active, "done": done, "total": total, "speed": speed}
            if active:
                self._entry(e.id)
                if stream not in e.downloads:
                    if self._downloads >= 32:
                        raise TransferError("同时下载的文件过多，请稍后重试。", 429)
                    self._downloads += 1
                e.downloads[stream] = state
            else:
                if e.downloads.pop(stream, None) is None:
                    return
                self._downloads -= 1
            e.download = next(reversed(e.downloads.values())) if e.downloads else state
            self._update(e)
