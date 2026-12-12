"""Paired LAN HTTP/WebSocket endpoints. The only served application is the phone page."""

from __future__ import annotations

import asyncio
import errno
import io
import ipaddress
import json
import os
import re
import secrets
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from importlib.resources import files
from typing import Any, BinaryIO
from urllib.parse import quote, unquote

import anyio
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, Response, StreamingResponse
from PIL import AvifImagePlugin, Image, ImageOps
from pillow_heif import register_heif_opener
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import ClientDisconnect
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .transfers import CHUNK, MAX_TEXT, Entry, Payload, Room, Source, TransferError, Upload

COOKIE = "aerodrop_session"
PREVIEW_INPUT_LIMIT = 32 * CHUNK
PREVIEW_PIXEL_LIMIT = 24_000_000


def _host_ok(host: str) -> bool:
    if not re.fullmatch(r"(?:[a-zA-Z0-9.]+)(?::[0-9]{1,5})?", host):
        return False
    name, _, port = host.partition(":")
    if port and not 0 < int(port) <= 65535:
        return False
    if name.lower() == "localhost":
        return True
    try:
        ipaddress.IPv4Address(name)
        return True
    except ValueError:
        return False


def _accept_origin(host: str, origin: str | None) -> bool:
    if not _host_ok(host):
        return False
    if origin is None:
        return True  # Native clients still require the random cookie or pairing secret.
    return origin in ("http://" + host, "https://" + host)


def _local(value: str) -> bool:
    try:
        return ipaddress.ip_address(value).is_loopback
    except ValueError:
        return False


class _LocalHeaders:
    """Validate browser origins without wrapping, reading or copying the upload stream."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        if not _accept_origin(headers.get("host", ""), headers.get("origin")):
            await JSONResponse({"detail": "请使用电脑显示的本地地址。"}, status_code=403)(scope, receive, send)
            return

        async def set_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                outgoing = MutableHeaders(scope=message)
                outgoing["X-Content-Type-Options"] = "nosniff"
                outgoing["Referrer-Policy"] = "no-referrer"
                outgoing["X-Frame-Options"] = "DENY"
                outgoing["Cache-Control"] = "no-store"
            await send(message)

        await self.app(scope, receive, set_headers)


async def _json(request: Request, limit: int) -> Payload:
    if request.headers.get("content-type", "").partition(";")[0].lower() != "application/json":
        raise TransferError("需要 JSON 请求。", 415)
    body = bytearray()
    async for part in request.stream():
        if len(part) > limit - len(body):
            raise TransferError("请求内容过大。", 413)
        body.extend(part)
    try:
        value = json.loads(body)
    except (ValueError, RecursionError) as err:
        raise TransferError("请求格式无效。") from err
    if not isinstance(value, dict):
        raise TransferError("请求格式无效。")
    return value


def _range(header: str | None, length: int) -> tuple[int, int]:
    if header is None:
        return 0, length
    match = re.fullmatch(r"bytes=(\d{0,20})-(\d{0,20})", header, re.ASCII)
    if not match or not any(match.groups()) or not length:
        raise TransferError("无法读取此字节范围。", 416)
    start, end = match.groups()
    if start:
        first = int(start)
        limit = min(length, int(end) + 1) if end else length
    else:
        first = max(0, length - int(end))
        limit = length
    if first >= limit:
        raise TransferError("无法读取此字节范围。", 416)
    return first, limit


async def _write(job: Upload, part: bytes | bytearray | memoryview, room: Room) -> None:
    await run_in_threadpool(job.writer.write, part)
    job.written += len(part)
    room.progress(job)


async def _upload_body(request: Request, job: Upload, room: Room) -> None:
    remaining = job.entry.size
    buffer = bytearray()
    stream = request.stream().__aiter__()
    while True:
        try:
            # This is an idle deadline for a single read, never a total transfer limit.
            with anyio.fail_after(120):
                received = await stream.__anext__()
        except StopAsyncIteration:
            break
        except TimeoutError as err:
            raise TransferError("上传长时间没有收到数据。", 408) from err
        remaining -= len(received)
        if remaining < 0:
            raise TransferError("实际数据超过声明的文件大小。")
        data = memoryview(received)
        while data:
            if not buffer and len(data) >= CHUNK:
                await _write(job, data[:CHUNK], room)
                data = data[CHUNK:]
            else:
                count = min(CHUNK - len(buffer), len(data))
                buffer.extend(data[:count])
                data = data[count:]
                if len(buffer) == CHUNK:
                    await _write(job, buffer, room)
                    buffer.clear()
    if buffer:
        await _write(job, buffer, room)
    if remaining:
        raise TransferError("上传不完整，请重新发送。")


class _FileResponse(StreamingResponse):
    """Close the file even when the socket disappears during ASGI's first send."""

    def __init__(self, body: AsyncIterator[bytes], cleanup: Callable[[], None], **kwargs: Any) -> None:
        super().__init__(body, **kwargs)
        self._cleanup = cleanup

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._cleanup()


def _file_response(room: Room, entry: Entry, file: BinaryIO, first: int, limit: int,
                   headers: dict[str, str], status: int) -> StreamingResponse:
    stream_id = secrets.token_hex(8)
    sent = 0
    started = time.monotonic()
    total = limit - first
    file.seek(first)
    room.downloading(entry, stream_id, 0, total, 0, True)

    def cleanup() -> None:
        file.close()
        room.downloading(entry, stream_id, sent, total, sent / max(time.monotonic() - started, 0.001), False)

    async def blocks() -> AsyncIterator[bytes]:
        nonlocal sent
        sampled, previous = started, 0
        while sent < total:
            room.check()
            data = await run_in_threadpool(file.read, min(CHUNK, total - sent))
            if not data:
                raise OSError("源文件在传输期间被截断。")
            if sent + len(data) == total:
                current = os.fstat(file.fileno())
                if not entry.matches(current):
                    raise OSError("源文件在传输期间已修改，请重新分享。")
            yield data
            sent += len(data)
            now = time.monotonic()
            if now - sampled >= 0.25:
                room.downloading(entry, stream_id, sent, total, (sent - previous) / (now - sampled), True)
                sampled, previous = now, sent

    return _FileResponse(blocks(), cleanup, status_code=status, headers=headers, media_type="application/octet-stream")


def _thumbnail(room: Room, key: str) -> bytes:
    entry, stream = room.open_file(key)
    with stream:
        # Some still-image decoders buffer their compressed input. Bound that separately
        # from decoded pixel count; original transfers always use the streaming endpoint.
        if not entry.wire()["thumbnail_url"] or entry.size > PREVIEW_INPUT_LIMIT:
            raise TransferError("没有可用预览。", 404)
        try:
            with Image.open(stream, formats=("JPEG", "PNG", "GIF", "WEBP", "BMP", "TIFF", "HEIF", "AVIF")) as img:
                img.draft("RGB", (640, 640))
                if img.width * img.height > PREVIEW_PIXEL_LIMIT and img.format == "HEIF":
                    # Prefer an iPhone's embedded preview to decoding a full 48 MP image.
                    img.draft("RGB", (192, 192))
                if img.width * img.height > PREVIEW_PIXEL_LIMIT:
                    raise TransferError("图像超出预览尺寸。", 404)
                img.thumbnail((640, 640), Image.Resampling.LANCZOS)
                oriented = ImageOps.exif_transpose(img)
                encoded = io.BytesIO()
                oriented.convert("RGB").save(encoded, format="JPEG", quality=78)
                if encoded.tell() > 192 * 1024:
                    encoded = io.BytesIO()
                    oriented.thumbnail((400, 400))
                    oriented.convert("RGB").save(encoded, format="JPEG", quality=65)
                data = encoded.getvalue()
                if len(data) <= 192 * 1024:
                    return data
        except (OSError, ValueError, SyntaxError, EOFError, RuntimeError, Image.DecompressionBombError) as err:
            raise TransferError("无法生成图片预览。", 404) from err
        raise TransferError("无法生成图片预览。", 404)


def create_app(room: Room) -> FastAPI:
    register_heif_opener(decode_threads=2, depth_images=False, aux_images=False)
    AvifImagePlugin.DEFAULT_MAX_THREADS = 2
    app = FastAPI(
        title="AeroDrop", docs_url=None, redoc_url=None, openapi_url=None,
        telemetry={"auto_configure": False, "tracing": False, "metrics": False, "logs": False},
    )
    assets = files("aerodrop").joinpath("assets")
    thumbnails = asyncio.Semaphore(2)
    app.add_middleware(_LocalHeaders)

    @app.exception_handler(TransferError)
    async def transfer_error(_request: Request, err: TransferError) -> JSONResponse:
        return JSONResponse({"detail": str(err)}, status_code=err.status)

    def role(request: Request) -> Source:
        return room.role(request.cookies.get(COOKIE), _local(request.client.host if request.client else ""))

    @app.get("/")
    async def index(request: Request) -> Response:
        host = request.headers["host"]
        return Response(assets.joinpath("mobile.html").read_bytes(), media_type="text/html", headers={
            "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            f"img-src 'self' data: blob:; connect-src 'self' ws://{host} wss://{host}; "
            "form-action 'none'; frame-ancestors 'none'; base-uri 'none'"
        })

    @app.get("/assets/{name}")
    async def asset(name: str) -> Response:
        types = {"mobile.css": "text/css", "mobile.js": "application/javascript"}
        if name not in types:
            raise TransferError("资源不存在。", 404)
        return Response(assets.joinpath(name).read_bytes(), media_type=types[name])

    @app.post("/api/pair")
    async def pair(request: Request) -> Response:
        data = await _json(request, 1024)
        key = room.pair(data.get("token"), _local(request.client.host if request.client else ""), request.cookies.get(COOKIE))
        response = JSONResponse({"ok": True})
        response.set_cookie(COOKIE, key, httponly=True, samesite="strict", path="/")
        return response

    @app.get("/api/state")
    async def snapshot(request: Request) -> Payload:
        role(request)
        return room.snapshot()

    @app.post("/api/text")
    async def text_message(request: Request) -> Payload:
        source = role(request)
        data = await _json(request, 6 * MAX_TEXT + 256)
        try:
            return room.send_text(data.get("text"), source)
        except UnicodeEncodeError as err:
            raise TransferError("文字编码无效。") from err

    @app.post("/api/files")
    async def receive(request: Request) -> Payload:
        source = role(request)
        try:
            name = unquote(request.headers.get("x-file-name", ""), errors="strict")
            raw_size = request.headers.get("x-file-size", "")
            if not re.fullmatch(r"[0-9]{1,19}", raw_size):
                raise ValueError
            size = int(raw_size)
            if "content-length" in request.headers and int(request.headers["content-length"]) != size:
                raise ValueError
        except (ValueError, UnicodeError) as err:
            raise TransferError("文件名编码或文件大小无效。") from err
        upload_id = request.headers.get("x-upload-id", "")
        if not re.fullmatch(r"[A-Za-z0-9_-]{0,80}", upload_id):
            raise TransferError("上传标识无效。")
        if request.headers.get("content-encoding", "identity") != "identity":
            raise TransferError("请发送未经压缩的原始文件。", 415)
        job: Upload | None = None
        try:
            job = await run_in_threadpool(room.begin, name, size, upload_id, source)
            await _upload_body(request, job, room)
            return await run_in_threadpool(room.finish, job)
        except ClientDisconnect as err:
            raise TransferError("传输已中断。", 400) from err
        except OSError as err:
            raise TransferError("磁盘空间不足。" if err.errno == errno.ENOSPC else "无法写入接收目录。",
                                507 if err.errno == errno.ENOSPC else 500) from err
        finally:
            if job is not None and job.entry.status == "uploading":
                room.abort(job)

    @app.api_route("/api/files/{key}/download", methods=["GET", "HEAD"])
    async def download(key: str, request: Request) -> Response:
        role(request)
        entry, f = await run_in_threadpool(room.open_file, key)
        owned = True
        try:
            header = request.headers.get("range")
            try:
                first, limit = _range(header, entry.size)
            except TransferError as err:
                return JSONResponse({"detail": str(err)}, status_code=416,
                                    headers={"Content-Range": f"bytes */{entry.size}"})
            headers = {
                "Accept-Ranges": "bytes", "Content-Length": str(limit - first),
                "Content-Disposition": "attachment; filename*=UTF-8''" + quote(entry.name, safe=""),
            }
            status = 206 if header is not None else 200
            if status == 206:
                headers["Content-Range"] = f"bytes {first}-{limit-1}/{entry.size}"
            if request.method == "HEAD":
                return Response(headers=headers, status_code=status, media_type="application/octet-stream")
            response = _file_response(room, entry, f, first, limit, headers, status)
            owned = False
            return response
        finally:
            if owned:
                f.close()

    @app.get("/api/files/{key}/thumbnail")
    async def preview(key: str, request: Request) -> Response:
        role(request)
        async with thumbnails:
            data = await run_in_threadpool(_thumbnail, room, key)
        return Response(data, media_type="image/jpeg")

    @app.websocket("/ws")
    async def updates(ws: WebSocket) -> None:
        session = ws.cookies.get(COOKIE)
        if not _accept_origin(ws.headers.get("host", ""), ws.headers.get("origin")):
            await ws.close(code=1008)
            return
        try:
            source = room.role(session, _local(ws.client.host if ws.client else ""))
            sub, initial = room.subscribe(session if source == "phone" else None)
        except TransferError:
            await ws.close(code=1008)
            return

        async def sender() -> None:
            await ws.send_json(initial)
            while True:
                await sub.wake.wait()
                for event in room.changes(sub):
                    await ws.send_json(event)

        async def reader() -> None:
            while True:
                msg = await ws.receive()
                if msg["type"] == "websocket.disconnect":
                    return

        try:
            await ws.accept()
            async with anyio.create_task_group() as group:
                async def connected(operation: Callable[[], Awaitable[None]]) -> None:
                    try:
                        await operation()
                    except (WebSocketDisconnect, OSError, TransferError):
                        pass
                    finally:
                        group.cancel_scope.cancel()

                group.start_soon(connected, reader)
                group.start_soon(connected, sender)
        finally:
            room.unsubscribe(sub)
            with anyio.move_on_after(1, shield=True):
                try:
                    await ws.close()
                except (RuntimeError, OSError, WebSocketDisconnect):
                    pass

    return app
