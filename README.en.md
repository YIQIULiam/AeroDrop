# AeroDrop

[![CI](https://github.com/YIQIULiam/AeroDrop/actions/workflows/ci.yml/badge.svg)](https://github.com/YIQIULiam/AeroDrop/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/YIQIULiam/AeroDrop?color=2563eb)](https://github.com/YIQIULiam/AeroDrop/releases)
[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](LICENSE)
[![Platform: Windows 10/11](https://img.shields.io/badge/Platform-Windows_10%2F11-0078d4)](https://github.com/YIQIULiam/AeroDrop/releases)

[简体中文](README.md) | English

Transfer original photos, videos, large files, and text snippets directly between a Windows PC and your phone over the same Wi-Fi / LAN. Open a single desktop window on your PC, scan the QR code with your phone's camera or browser, and transfer straight across your local network—no cloud relay, no account, and no internet connection required.

<p align="center">
  <img src="docs/desktop.png" alt="AeroDrop Windows desktop workspace (demo session)" width="680">
  <img src="docs/mobile.png" alt="AeroDrop mobile browser page (demo session)" width="215">
</p>

## Quick Start

**Option 1 — Portable Windows Build (No Python Required)**

1. Download the latest `AeroDrop-v*-windows-x64.zip` from [**GitHub Releases**](https://github.com/YIQIULiam/AeroDrop/releases) and extract the entire `AeroDrop` folder to a writable directory.
2. Double-click **`AeroDrop.exe`**. When Windows Defender Firewall prompts on first launch, allow access on **Private networks**.
3. Connect your PC and phone to the same Wi-Fi (or Ethernet on the same router) and scan the QR code shown in the window.

**Option 2 — Run from Source**

1. Install 64-bit Python 3.10+ on Windows 10/11. Clone this repository or extract the source ZIP.
2. Double-click **`install.bat`** to create a dedicated `.venv` and install dependencies. Windows 10/11 uses Microsoft Edge WebView2 Evergreen Runtime ([installation guide](https://learn.microsoft.com/microsoft-edge/webview2/concepts/distribution)).
3. Double-click **`启动AeroDrop.bat`** (or the generated `AeroDrop.lnk` shortcut) to open the desktop window without a console window.

## Transferring Files & Text

| Action | How it works |
| --- | --- |
| **Phone → PC** | Tap **Photos & Videos** or **Choose Files** at the bottom of the mobile page (multi-select supported). Up to 3 files stream concurrently with live per-file progress and speed; remaining files queue automatically. |
| **PC → Phone** | Drag files or folders from File Explorer into the drop zone, or use the file/folder buttons. Folders expand with relative paths preserved so your phone can download individual files on demand. |
| **Two-way Text** | Type and send from either device, or click **Paste & Send** on desktop to push clipboard text in one click. Up to 64 KiB (UTF-8) per message. |
| **Original Quality** | Thumbnails are generated separately for previews; downloads and uploads always stream the untouched original file bytes (including HEIC/MOV). |
| **Light & Dark Theme** | Both desktop and mobile start in light mode with independent dark-mode toggles. |
| **Revoke / End Session** | Removing an entry on the PC revokes its share link without deleting the file on disk. Closing the desktop window ends the session and invalidates pairing credentials. |

### Where Files Are Saved

On first launch, AeroDrop creates **`D:\AeroDrop`** if a `D:` drive exists, or **`%USERPROFILE%\AeroDrop`** otherwise. You can open or change the destination directory from the desktop window at any time (preferences are stored in `%LOCALAPPDATA%\AeroDrop\settings.json`).

Incoming uploads are archived by local date (`D:\AeroDrop\YYYY-MM-DD\video.mov`) with automatic collision renaming (`video (1).mov`). Uploads stream to temporary `.part` files and are published only after byte-count verification; interrupted uploads are cleaned up automatically and can be retried from the phone.

### Security & Networking Notes

- **Per-session pairing & anti-rebinding:** Each launch generates a fresh pairing token exchanged for an `HttpOnly` session cookie. The local server strictly validates `Host` and `Origin` headers to block cross-origin / DNS-rebinding requests, while the WebView2 desktop bridge is gated by a random capability secret and strict CSP.
- **Adapter selection:** Physical Wi-Fi and Ethernet adapters are prioritized over virtual adapters. Default port is TCP `8765`, falling back automatically if occupied.
- **Trusted LAN:** Traffic runs over local HTTP without TLS for frictionless phone browser pairing—use on trusted private networks without router AP/guest isolation.

## Development & Testing

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install ".[test]"
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\pythonw.exe -I -m aerodrop
```

To run the **2 GiB + 17 bytes** streaming round-trip verification (checks SHA-256 integrity across the 2 GiB boundary):

```powershell
$env:AERODROP_TEST_2GIB = "1"
.\.venv\Scripts\python.exe -m pytest -q tests/test_stream_round_trip.py
Remove-Item Env:AERODROP_TEST_2GIB
```

## Project Structure

```text
AeroDrop/
├─ install.bat / 启动AeroDrop.bat
├─ pyproject.toml
├─ src/aerodrop/
│  ├─ __init__.py, __main__.py, app.py   Entry point, listener lifecycle
│  ├─ network.py, settings.py            NIC detection, save path & preferences
│  ├─ server.py, transfers.py            FastAPI, WebSocket, room state & file streaming
│  ├─ desktop.py                         WebView2 window, drag-drop, QR & clipboard
│  └─ assets/                            Desktop & mobile HTML, CSS, JavaScript
└─ tests/                                Pytest suite
```

## License

Released under the [MIT + NO CLAUDE License (MITNC-1.0)](LICENSE).
