"""ASGI and storage checks against isolated directories and in-process clients."""

from __future__ import annotations

import asyncio
import io
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from PIL import Image
from starlette.types import Message, Receive, Scope, Send
from starlette.websockets import WebSocketDisconnect

from aerodrop.server import _range, _upload_body, create_app
from aerodrop.transfers import CHUNK, MAX_TEXT, Room, TransferError, Upload, _candidate, safe_name

HOST = "http://127.0.0.1"
WS = "ws://127.0.0.1/ws"


@pytest.fixture
def room(tmp_path: Path) -> Room:
    return Room(lambda: tmp_path / "inbox")


@pytest.fixture
def phone(room: Room) -> Iterator[TestClient]:
    with TestClient(create_app(room), base_url=HOST) as client:
        paired = client.post("/api/pair", json={"token": room.token})
        assert paired.status_code == 200
        assert "HttpOnly" in paired.headers["set-cookie"] and "SameSite=strict" in paired.headers["set-cookie"]
        yield client


def headers(name: str, size: int) -> dict[str, str]:
    return {"X-File-Name": quote(name, safe=""), "X-File-Size": str(size), "X-Upload-Id": "send-1"}


def test_upload_download_unicode_original_bytes_and_ranges(phone: TestClient, room: Room, tmp_path: Path) -> None:
    raw = bytes(range(256)) * (CHUNK // 128 + 1)
    name = "原画 01%.mov"
    sent = phone.post("/api/files", headers=headers(name, len(raw)), content=raw)
    assert sent.status_code == 200, sent.text
    item = sent.json()
    assert (item["source"], item["name"], item["size"], item["done"], item["status"]) == (
        "phone", name, len(raw), len(raw), "ready"
    )
    assert item["upload_id"] == "send-1" and item["speed"] > 0
    path = tmp_path / "inbox" / date.today().isoformat() / name
    assert room.location(item["id"]) == path and path.read_bytes() == raw
    url = item["download_url"]
    reply = phone.get(url)
    assert reply.content == raw and reply.headers["accept-ranges"] == "bytes"
    assert quote(name) in reply.headers["content-disposition"]
    assert phone.head(url).headers["content-length"] == str(len(raw))
    for request_range, first, last in [("bytes=3-9", 3, 10), ("bytes=-17", len(raw)-17, len(raw)),
                                       (f"bytes={len(raw)-8}-", len(raw)-8, len(raw))]:
        partial = phone.get(url, headers={"Range": request_range})
        assert partial.status_code == 206 and partial.content == raw[first:last]
        assert partial.headers["content-range"] == f"bytes {first}-{last-1}/{len(raw)}"
    for invalid in ["bytes=10-9", "bytes=0-1,3-4", f"bytes={len(raw)}-", "bytes=-0"]:
        r = phone.get(url, headers={"Range": invalid})
        assert r.status_code == 416 and r.headers["content-range"] == f"bytes */{len(raw)}"
    assert _range("bytes=4294967296-", 2**33) == (2**32, 2**33)
    final = phone.get("/api/state").json()["records"][0]
    assert final["download"]["active"] is False and final["download"]["done"] == 8
    assert room.dismiss(item["id"]) and path.is_file() and phone.get(url).status_code == 404


def test_empty_file(phone: TestClient) -> None:
    item = phone.post("/api/files", content=b"", headers=headers("空文件", 0)).json()
    assert item["size"] == 0
    assert phone.get(item["download_url"]).content == b""
    assert phone.get(item["download_url"], headers={"range": "bytes=0-0"}).status_code == 416


@pytest.mark.parametrize("name", ["../note", "a\\b", "con.txt", "nul", "COM¹.jpg", "stream:ads", "x. ", "bad\x00name", ""])
def test_invalid_name(name: str, phone: TestClient) -> None:
    assert phone.post("/api/files", headers=headers(name, 0), content=b"").status_code == 400
    assert phone.get("/api/state").json()["records"] == []


@pytest.mark.parametrize("chunks,declared", [([b"12"], 3), ([b"1234"], 3)])
def test_incomplete_or_oversized_chunked_request(chunks: list[bytes], declared: int, phone: TestClient,
                                                  tmp_path: Path) -> None:
    result = phone.post("/api/files", headers=headers("partial.bin", declared), content=iter(chunks))
    assert result.status_code == 400
    assert phone.get("/api/state").json()["records"] == []
    assert all(path.is_dir() for path in tmp_path.rglob("*"))


def test_chunk_size_is_bounded_before_writing(room: Room, monkeypatch: pytest.MonkeyPatch) -> None:
    from aerodrop import server

    chunks = [b"a" * (3 * CHUNK + 15), b"b" * (CHUNK + 1)]
    pieces: list[int] = []
    original = server._write

    async def observe(job: Upload, block: bytes | bytearray | memoryview, target_room: Room) -> None:
        pieces.append(len(block))
        await original(job, block, target_room)

    monkeypatch.setattr(server, "_write", observe)
    messages = iter([{"type": "http.request", "body": block, "more_body": index == 0}
                     for index, block in enumerate(chunks)])

    async def receive() -> Message:
        return next(messages)

    request = Request({"type": "http", "method": "POST"}, receive)
    job = room.begin("large.bin", sum(map(len, chunks)), "", "phone")
    asyncio.run(_upload_body(request, job, room))
    room.finish(job)
    assert pieces == [CHUNK] * 4 + [16]
    assert room.location(job.entry.id).read_bytes() == b"".join(chunks)


def test_atomic_concurrent_collision_preserves_every_file(room: Room, tmp_path: Path) -> None:
    folder = tmp_path / "inbox" / date.today().isoformat()
    folder.mkdir(parents=True)
    (folder / "clip.mov").write_bytes(b"existing")

    def store(index: int) -> str:
        job = room.begin("clip.mov", 1, str(index), "phone")
        job.written = job.writer.write(bytes([index]))
        return room.finish(job)["name"]

    with ThreadPoolExecutor(max_workers=6) as pool:
        names = list(pool.map(store, range(10)))
    assert len(set(names)) == 10
    assert (folder / "clip.mov").read_bytes() == b"existing"
    assert [(folder / name).read_bytes() for name in names] == [bytes([n]) for n in range(10)]
    assert not list(folder.glob("*.part"))


def test_folder_publication_identity_and_no_public_management(phone: TestClient, room: Room, tmp_path: Path) -> None:
    root = tmp_path / "holiday"
    file = root / "day1" / "film.mp4"
    file.parent.mkdir(parents=True)
    file.write_bytes(b"original")
    item, = room.publish([root, file])
    assert item["relative_path"] == "holiday/day1/film.mp4" and item["source"] == "pc"
    assert str(tmp_path) not in str(phone.get("/api/state").json())
    url = item["download_url"]
    assert phone.get(url).content == b"original"
    assert phone.delete(url).status_code == 405 and file.is_file()
    file.write_bytes(b"changed!!!")
    assert phone.get(url).status_code == 409
    file.unlink()
    assert phone.get(url).status_code == 410


def test_original_image_and_bounded_rendered_preview(phone: TestClient, room: Room, tmp_path: Path) -> None:
    path = tmp_path / "photo.png"
    Image.new("RGB", (1400, 1000), (245, 95, 185)).save(path)
    item, = room.publish([path])
    response = phone.get(item["thumbnail_url"])
    assert response.status_code == 200 and response.headers["content-type"] == "image/jpeg"
    with Image.open(io.BytesIO(response.content)) as preview:
        assert max(preview.size) == 640 and preview.format == "JPEG"
    assert len(response.content) <= 192 * 1024 and phone.get(item["download_url"]).content == path.read_bytes()
    path.write_text("<html>not an image</html>")
    invalid, = room.publish([path])
    assert phone.get(invalid["thumbnail_url"]).status_code == 404


@pytest.mark.parametrize("suffix,fmt", [("heic", "HEIF"), ("heif", "HEIF"), ("avif", "AVIF")])
def test_phone_photo_preview_preserves_container(suffix: str, fmt: str, phone: TestClient) -> None:
    photo = io.BytesIO()
    Image.new("RGB", (1200, 800), (30, 140, 90)).save(photo, format=fmt, quality=70)
    original = photo.getvalue()
    item = phone.post("/api/files", content=original, headers=headers(f"相片.{suffix}", len(original))).json()
    rendered = phone.get(item["thumbnail_url"])
    assert rendered.status_code == 200 and rendered.headers["content-type"] == "image/jpeg"
    with Image.open(io.BytesIO(rendered.content)) as preview:
        assert preview.format == "JPEG" and max(preview.size) == 640
    assert phone.get(item["download_url"]).content == original


def test_preview_limits_do_not_limit_original_downloads(phone: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from aerodrop import server

    photo = io.BytesIO()
    Image.new("RGB", (64, 64), (20, 90, 150)).save(photo, format="PNG")
    raw = photo.getvalue()
    item = phone.post("/api/files", headers=headers("bounded.png", len(raw)), content=raw).json()
    monkeypatch.setattr(server, "PREVIEW_PIXEL_LIMIT", 4095)
    assert phone.get(item["thumbnail_url"]).status_code == 404
    monkeypatch.setattr(server, "PREVIEW_PIXEL_LIMIT", 4096)
    monkeypatch.setattr(server, "PREVIEW_INPUT_LIMIT", len(raw)-1)
    assert phone.get(item["thumbnail_url"]).status_code == 404
    assert phone.get(item["download_url"]).content == raw


def test_auth_origin_and_loopback_only_desktop(room: Room, phone: TestClient) -> None:
    with TestClient(create_app(room), base_url=HOST) as stranger:
        assert stranger.get("/api/state").status_code == 401
        assert stranger.post("/api/pair", json={"token": room.desktop_token}).status_code == 403
        assert stranger.post("/api/pair", json={"token": "x"}).status_code == 403
        assert stranger.get("/assets/desktop.html").status_code == 404
        with pytest.raises(WebSocketDisconnect), stranger.websocket_connect(WS):
            pass
    assert phone.get("/api/state", headers={"Host": "other.example"}).status_code == 403
    assert phone.post("/api/text", json={"text": "wrong origin"}, headers={"Origin": "http://other.example"}).status_code == 403
    with pytest.raises(WebSocketDisconnect), phone.websocket_connect(WS, headers={"Origin": "http://other.example"}):
        pass
    app = create_app(room)

    async def loopback(scope: Scope, receive: Receive, send: Send) -> None:
        await app({**scope, "client": ("127.0.0.1", 12345)}, receive, send)

    with TestClient(loopback, base_url=HOST) as desktop:
        assert desktop.post("/api/pair", json={"token": room.desktop_token}).status_code == 200
        with desktop.websocket_connect(WS) as connection:
            assert connection.receive_json()["peers"] == 0
        assert desktop.post("/api/text", json={"text": "本机"}).json()["source"] == "pc"


def test_websocket_push_snapshot_reconnect_text_and_peers(room: Room, phone: TestClient) -> None:
    with phone.websocket_connect(WS, headers={"Origin": HOST}) as ws:
        assert ws.receive_json() == {"type": "snapshot", "records": [], "peers": 1}
        with phone.websocket_connect(WS) as second_tab:
            assert ws.receive_json() == {"type": "peers", "peers": 1}
            assert second_tab.receive_json()["peers"] == 1
            item = phone.post("/api/text", json={"text": "保留原文\n<本地> 📱"}).json()
            assert item["source"] == "phone" and item["text"] == "保留原文\n<本地> 📱"
            assert ws.receive_json() == {"type": "upsert", "record": item}
            item = room.send_text("电脑发回的文本")
            assert ws.receive_json() == {"type": "upsert", "record": item}
            assert room.dismiss(item["id"])
            assert ws.receive_json() == {"type": "remove", "id": item["id"]}
    assert room.snapshot()["peers"] == 0
    with phone.websocket_connect(WS) as reconnected:
        snapshot = reconnected.receive_json()
        assert snapshot["peers"] == 1 and len(snapshot["records"]) == 1
        assert snapshot["records"][0]["source"] == "phone"


def test_limits_and_slow_subscriber_resync(room: Room, phone: TestClient) -> None:
    assert phone.post("/api/text", json={"text": "x" * (MAX_TEXT + 1)}).status_code == 400
    assert phone.post("/api/text", json={"text": " "}).status_code == 400
    assert phone.post("/api/pair", json={"token": "s" * 2048}).status_code == 413
    assert phone.post("/api/pair", content=b"x").status_code == 415

    async def catch_up() -> None:
        sub, _ = room.subscribe(None)
        for n in range(300):
            room.send_text(str(n))
        event, = room.changes(sub)
        assert event["type"] == "snapshot" and len(event["records"]) == 300
        room.unsubscribe(sub)

    asyncio.run(catch_up())
    room.close()
    assert phone.get("/api/state").status_code == 410


def test_collision_of_max_length_names_stays_valid() -> None:
    name = "a" * 251 + ".jpg"
    assert safe_name(_candidate(name, 0)) == name
    for count in (1, 10, 12000):
        renamed = safe_name(_candidate(name, count))
        assert len(renamed) == 255 and renamed.endswith(f" ({count}).jpg")


def test_substituted_staging_file_is_neither_shared_nor_deleted(room: Room) -> None:
    job = room.begin("file.txt", 1, "phone-7", "phone")
    job.written = job.writer.write(b"a")
    job.writer.close()
    job.part.rename(job.part.with_suffix(".other"))
    job.part.write_bytes(b"x")
    with pytest.raises(TransferError):
        room.finish(job)
    room.abort(job)
    assert job.part.read_bytes() == b"x"
    assert room.snapshot()["records"] == []


def test_disconnected_upload_discards_partial_file_and_record(room: Room, tmp_path: Path) -> None:
    app = create_app(room)
    cookie = room.pair(room.token, False, None)
    messages: list[Message] = [{"type": "http.request", "body": b"a" * CHUNK, "more_body": True},
                               {"type": "http.disconnect"}]
    sent: list[Message] = []

    async def receive() -> Message:
        return messages.pop(0)

    async def send(message: Message) -> None:
        sent.append(message)

    scope = {"type": "http", "method": "POST", "path": "/api/files", "scheme": "http", "query_string": b"",
             "headers": [(b"host", b"127.0.0.1"), (b"x-file-name", b"interrupted.mov"),
                         (b"x-file-size", str(2 * CHUNK).encode()), (b"cookie", f"aerodrop_session={cookie}".encode())]}
    asyncio.run(app(scope, receive, send))
    assert sent[0]["status"] == 400
    assert room.snapshot()["records"] == [] and all(p.is_dir() for p in tmp_path.rglob("*"))


def test_file_progress_reaches_live_clients_without_polling(phone: TestClient) -> None:
    with phone.websocket_connect(WS) as ws:
        assert ws.receive_json()["type"] == "snapshot"
        item = phone.post("/api/files", content=b"123", headers=headers("sample.txt", 3)).json()
        assert ws.receive_json()["record"]["status"] == "uploading"
        while ws.receive_json()["record"]["status"] != "ready":
            pass
        assert phone.get(item["download_url"]).content == b"123"
        started = ws.receive_json()["record"]["download"]
        assert started["active"] and started["total"] == 3
        while True:
            finished = ws.receive_json()["record"]["download"]
            if not finished["active"]:
                break
        assert finished["done"] == finished["total"] == 3 and finished["speed"] > 0
