"""Enumerate local interfaces without contacting a DNS server or an Internet host."""

from __future__ import annotations

import ipaddress
import socket
import sys
from dataclasses import dataclass

import psutil

_VIRTUAL = (
    "vethernet", "veth", "hyper-v", "wsl", "docker", "virtualbox", "vmware",
    "vpn", "wireguard", "wintun", "tailscale", "zerotier", "loopback", "tap-windows",
    "utun", "teredo", "虚拟", "环回", "隧道",
)
_WIFI = ("wi-fi", "wifi", "wlan", "wireless", "802.11", "无线")


@dataclass(frozen=True)
class Interface:
    ip: str
    name: str
    virtual: bool = False


def _windows_adapters() -> dict[str, tuple[str, bool]]:
    """Use the driver description when a virtual NIC has a generic Ethernet name."""
    if sys.platform != "win32":
        return {}
    import winreg

    network_class = "{4d36e972-e325-11ce-bfc1-08002be10318}"
    control = r"SYSTEM\CurrentControlSet\Control"
    result: dict[str, tuple[str, bool]] = {}
    try:
        drivers = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, rf"{control}\Class\{network_class}")
    except OSError:
        return result
    with drivers:
        for index in range(winreg.QueryInfoKey(drivers)[0]):
            try:
                subkey = winreg.EnumKey(drivers, index)
                if not subkey.isdecimal():
                    continue
                with winreg.OpenKey(drivers, subkey) as info:
                    guid = winreg.QueryValueEx(info, "NetCfgInstanceId")[0]
                    desc = str(winreg.QueryValueEx(info, "DriverDesc")[0])
                    flags = int(winreg.QueryValueEx(info, "Characteristics")[0])
                link = rf"{control}\Network\{network_class}\{guid}\Connection"
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, link) as conn:
                    alias = str(winreg.QueryValueEx(conn, "Name")[0])
                result[alias.casefold()] = (desc, bool(flags & 0x01 and not flags & 0x04))
            except (OSError, ValueError):
                continue
    return result


def list_interfaces() -> list[Interface]:
    metadata = _windows_adapters()
    stats = psutil.net_if_stats()
    candidates: list[tuple[tuple[bool, bool, bool, bool, str, int], Interface]] = []
    for name, addresses in psutil.net_if_addrs().items():
        if name in stats and not stats[name].isup:
            continue
        desc, virtual_driver = metadata.get(name.casefold(), ("", False))
        label = f"{name} {desc}".casefold()
        virtual = virtual_driver or any(marker in label for marker in _VIRTUAL)
        wifi = any(marker in label for marker in _WIFI)
        for address in addresses:
            if address.family != socket.AF_INET:
                continue
            try:
                ip = ipaddress.IPv4Address(address.address)
            except ipaddress.AddressValueError:
                continue
            if ip.is_loopback or ip.is_multicast or ip.is_unspecified or ip.is_reserved:
                continue
            rank = (virtual, ip.is_link_local, not wifi, not ip.is_private, name.casefold(), int(ip))
            candidates.append((rank, Interface(str(ip), name, virtual)))
    physical = any(not item.virtual for _, item in candidates)
    seen: set[str] = set()
    interfaces: list[Interface] = []
    for _, item in sorted(candidates, key=lambda pair: pair[0]):
        if item.ip not in seen and not (physical and item.virtual):
            interfaces.append(item)
            seen.add(item.ip)
    return interfaces
