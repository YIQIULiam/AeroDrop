# AeroDrop

[![CI](https://github.com/YIQIULiam/AeroDrop/actions/workflows/ci.yml/badge.svg)](https://github.com/YIQIULiam/AeroDrop/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/YIQIULiam/AeroDrop?color=2563eb)](https://github.com/YIQIULiam/AeroDrop/releases)
[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](LICENSE)
[![Platform: Windows 10/11](https://img.shields.io/badge/Platform-Windows_10%2F11-0078d4)](https://github.com/YIQIULiam/AeroDrop/releases)

简体中文 | [English](README.en.md)

在同一个 Wi-Fi 下，用 Windows 电脑与手机互传原图、视频、文件和文字。电脑开一个桌面窗口，手机扫码即用。两端直接连接，传输期间无需互联网。

<p align="center">
  <img src="docs/desktop.png" alt="AeroDrop 桌面传输工作台（演示数据）" width="680">
  <img src="docs/mobile.png" alt="AeroDrop 手机扫码网页端（演示数据）" width="215">
</p>

## 第一次使用

**方式一：下载免安装版（推荐普通用户）**

1. 前往 [**GitHub Releases**](https://github.com/YIQIULiam/AeroDrop/releases) 下载最新的 `AeroDrop-v*-windows-x64.zip`，完整解压到任意可写目录（保留 `AeroDrop` 文件夹内的所有文件）。
2. 双击 **`AeroDrop.exe`** 直接打开窗口，无需安装 Python。首次启动若出现 Windows 防火墙提示，勾选 **“专用网络”** 并允许访问，再用手机扫码即可互传。

**方式二：从源码一键安装**

1. 在 Windows 10/11 安装 64 位 Python 3.10 或更高版本。克隆仓库，或在 GitHub 的 **Code → Download ZIP** 下载源码并完整解压到可写目录。
2. 双击 **`install.bat`**。它会创建项目专用的 `.venv` 并安装依赖，首次安装需要联网。若系统提示缺少 WebView2 Runtime，请安装微软的 Evergreen Runtime 后重新启动。[微软 WebView2 安装说明](https://learn.microsoft.com/zh-cn/microsoft-edge/webview2/concepts/distribution)
3. 双击 **`启动AeroDrop.bat`**。窗口由 `pythonw.exe` 运行。安装器还会在同一目录创建 **AeroDrop 快捷方式**，双击它可直接进入窗口，全程跳过命令提示符。
4. 首次启动若出现 Windows 防火墙提示，请勾选 **“专用网络”** 并允许访问。电脑和手机连接同一个受信任的 Wi-Fi，电脑也可通过网线连接同一路由器。
5. 用手机相机、浏览器或微信扫描窗口里的二维码。手机显示已连接后即可发送；从电脑拖一个文件到投放区，手机的“电脑发来”列表也会立即出现下载入口。

## 文件与文字怎么传

| 操作 | 方法 |
| --- | --- |
| 手机 → 电脑 | 点底部“照片与视频”或“选文件”，可多选。每个文件单独展示进度与速度，同时最多上传 3 个，余下的排队发送。 |
| 电脑 → 手机 | 将文件或文件夹从资源管理器拖到投放区，也可以用窗口里的文件、文件夹选择按钮。文件夹会展开为各个文件，记录保留相对路径，手机按需逐个下载。 |
| 文字互传 | 在任意一端输入后发送。在电脑上点“粘贴发送”可立即发送剪贴板中的文字。接收方在记录上点复制。每条文字上限 64 KiB（UTF-8）。 |
| 查看原件 | 从文件记录打开所在文件夹，或在手机上点下载。图片预览是独立生成的缩略图，下载始终读取原始文件。手机若提供“原图/原始格式”选项，请选中它；也可用“选文件”直接选择已有原件。 |
| 切换外观 | 桌面和手机均默认浅色，各有独立的深色切换按钮。 |
| 结束共享 | 在电脑上移除记录即可撤下该分享，磁盘文件保留。关闭桌面窗口会结束本次会话和正在进行的传输；已经接收完成的文件可继续从保存目录打开。 |

### 保存位置

Windows 有 D 盘时，首次启动自动创建 **`D:\AeroDrop`**；无 D 盘时使用 **`%USERPROFILE%\AeroDrop`**。电脑端可打开保存目录或改选其他目录。手动选择的目录优先，之后的上传会写入新位置。桌面偏好保存在 `%LOCALAPPDATA%\AeroDrop\settings.json`。

接收的文件按电脑本地日期归档，路径格式为 `D:\AeroDrop\YYYY-MM-DD\视频.mov`。若两台手机同时发来同名文件，后保存的一份会得到 `视频 (1).mov`。上传过程中使用临时文件，完整接收并核对字节数后才发布；连接中断会撤去该次上传并清理临时文件。可从手机重试上传。

### 连接与手机浏览器

- 二维码在本机生成，含本次会话的配对凭证。手动连接请用电脑的**复制连接链接**功能，保留完整链接。配对的设备可看到本次房间里的共享内容；关闭窗口再启动会生成新的配对凭证。
- 网卡列表优先显示实际的 Wi-Fi 和以太网地址。有多张网卡时，选和手机处于同一局域网的一项，再扫更新后的二维码。默认端口是 TCP 8765，遇到占用会换到可用端口，窗口总是显示实际地址。
- 扫码后网页无法打开时，请检查 Windows 专用网络防火墙授权以及路由器是否启用了访客隔离。传输走本地 HTTP，内容未作 TLS 加密，适合自己的受信任网络。
- 手机浏览器限制剪贴板权限时，可在输入框内长按粘贴，或长按选中的接收文字复制。若微信限制保存下载，请在菜单选择“在浏览器中打开”；需要配对时，用同一浏览器重新打开电脑复制的完整链接。[浏览器剪贴板权限说明](https://developer.mozilla.org/zh-CN/docs/Web/API/Clipboard_API)
- 大文件会边读边写，下载由浏览器原生处理。保持页面在前台直到上传完成，保存盘需要足够空间且支持所传文件大小。显示的速度为实际传输采样值，取决于无线信号、网卡、硬盘及手机。

## 从源码运行与测试

在项目目录的 PowerShell 中执行：

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install ".[test]"
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\pythonw.exe -I -m aerodrop
```

修改源码时，可将安装命令改为 `pip install -e ".[test]"`。移动解压后的项目目录，应在新位置重新创建虚拟环境并运行安装脚本。

常规测试使用临时目录和本机回环地址。要复验 **2 GiB + 17 字节**的大文件往返，请先确认测试临时盘有足够空间，再执行下列命令。测试逐块生成数据，核对下载的 SHA-256，并读取跨过 2 GiB 边界的一段数据。

```powershell
$env:AERODROP_TEST_2GIB = "1"
.\.venv\Scripts\python.exe -m pytest -q tests/test_stream_round_trip.py
Remove-Item Env:AERODROP_TEST_2GIB
```

## 项目结构

```text
AeroDrop/
├─ install.bat
├─ 启动AeroDrop.bat
├─ pyproject.toml
├─ README.md
├─ src/aerodrop/
│  ├─ __init__.py、__main__.py、app.py   入口、监听端口与服务生命周期
│  ├─ network.py、settings.py            网卡检测、接收目录与外观设置
│  ├─ server.py、transfers.py            FastAPI、WebSocket、传输记录与文件流
│  ├─ desktop.py                        原生窗口、拖放、二维码与剪贴板
│  └─ assets/                           双端的 HTML、CSS、JavaScript
└─ tests/                               pytest 测试
```

## 许可证

本项目采用 [MITNC-1.0 许可证](LICENSE)。
