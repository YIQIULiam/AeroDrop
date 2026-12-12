"""Run the live socket round trip with AERODROP_TEST_2GIB=1 for the large-file case."""
import hashlib
import http.client
import json
import os
import tempfile
from contextlib import closing
from pathlib import Path

from aerodrop.app import serve_room
from aerodrop.transfers import CHUNK, Room


def test_live_stream_integrity(tmp_path: Path) -> None:
    boundary = 2**31 if os.getenv("AERODROP_TEST_2GIB") == "1" else 3 * CHUNK
    with tempfile.TemporaryDirectory(dir=tmp_path) as receive_dir:
        _round_trip(Path(receive_dir), boundary)


def _round_trip(receive_dir: Path, boundary: int) -> None:
    length = boundary + 17
    room = Room(lambda: receive_dir)
    block = bytes(range(256)) * (CHUNK // 256)
    expected = hashlib.sha256()
    actual = hashlib.sha256()
    with serve_room(room, host="127.0.0.1", port=0) as port:
        with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=60)) as conn:
            conn.request("POST", "/api/pair", json.dumps({"token": room.token}),
                         {"Content-Type": "application/json"})
            with conn.getresponse() as paired:
                assert paired.status == 200
                cookie = paired.headers["Set-Cookie"].split(";", 1)[0]
                paired.read()
            conn.putrequest("POST", "/api/files")
            headers = {"Content-Length": str(length), "X-File-Size": str(length),
                       "X-File-Name": "original.mov", "Cookie": cookie,
                       "Content-Type": "application/octet-stream"}
            for name, value in headers.items():
                conn.putheader(name, value)
            conn.endheaders()
            for offset in range(0, length, CHUNK):
                piece = block[:min(CHUNK, length - offset)]
                conn.send(piece)
                expected.update(piece)
            with conn.getresponse() as result:
                assert result.status == 200
                download_url = json.load(result)["download_url"]
            conn.request("GET", download_url, headers={"Cookie": cookie})
            with conn.getresponse() as download:
                assert download.status == 200
                assert int(download.headers["Content-Length"]) == length
                while chunk := download.read(CHUNK):
                    actual.update(chunk)
                assert actual.digest() == expected.digest()
            conn.request("GET", download_url, headers={"Cookie": cookie, "Range": f"bytes={boundary - 7}-"})
            with conn.getresponse() as segment:
                assert segment.status == 206
                assert segment.read() == block[-7:] + block[:17]
