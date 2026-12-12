"""Exercise the socket and desktop-session lifecycle used by the Windows launcher."""

import json
from pathlib import Path

import httpx
from websockets.sync.client import connect

from aerodrop.app import _listener, serve_room
from aerodrop.transfers import Room


def test_busy_port_and_live_room(tmp_path: Path) -> None:
    room = Room(lambda: tmp_path)
    host = "127.0.0.1"
    with _listener(host, 0) as occupied:
        busy_port = occupied.getsockname()[1]
        with serve_room(room, host=host, port=busy_port) as port:
            assert port != busy_port
            origin = f"http://{host}:{port}"
            with httpx.Client(base_url=origin, trust_env=False) as phone:
                phone.post("/api/pair", json={"token": room.token}).raise_for_status()
                session = phone.cookies["aerodrop_session"]
                with connect(f"ws://{host}:{port}/ws", origin=origin, open_timeout=5, proxy=None,
                             additional_headers={"Cookie": f"aerodrop_session={session}"}) as ws:
                    initial = json.loads(ws.recv(timeout=5))
                    assert initial["type"] == "snapshot" and initial["peers"] == 1
                    message = "手机 → 桌面"
                    response = phone.post("/api/text", json={"text": message})
                    response.raise_for_status()
                    assert json.loads(ws.recv(timeout=5))["record"]["text"] == message
                    assert room.snapshot()["records"][0]["source"] == "phone"
                    desktop = room.send_text("桌面 → 手机")
                    assert json.loads(ws.recv(timeout=5))["record"]["id"] == desktop["id"]
