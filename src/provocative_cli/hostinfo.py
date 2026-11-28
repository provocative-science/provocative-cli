"""Host identity: enough for support to find the machine, nothing more."""

from __future__ import annotations

import os
import platform
import socket
from typing import Any, Dict, Optional

DMI_FIELDS = (
    "sys_vendor",
    "product_name",
    "product_serial",  # root only
    "board_name",
    "board_serial",  # root only
    "chassis_serial",  # root only
    "bios_version",
    "bios_date",
)


def _read(path: str) -> Optional[str]:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read().strip() or None
    except OSError:
        return None


def _os_release(root: str) -> Optional[str]:
    text = _read(os.path.join(root, "etc/os-release")) or ""
    for line in text.splitlines():
        if line.startswith("PRETTY_NAME="):
            return line.split("=", 1)[1].strip().strip('"')
    return None


def _primary_ip() -> Optional[str]:
    """Source address the kernel would use for an outbound packet. Sends nothing."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))  # TEST-NET-1; UDP connect() transmits no packet
        return s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()


def _read_host(root: str, rel: str) -> Optional[str]:
    """Read a host file: under the host root first, then our own view (same kernel)."""
    v = _read(os.path.join(root, rel))
    if v is None and root not in ("", "/"):
        v = _read(os.path.join("/", rel))
    return v


# Placeholders that firmware leaves in SMBIOS instead of real values.
DMI_PLACEHOLDERS = {"to be filled by o.e.m.", "default string", "not specified", "not applicable",
                    "system serial number", "system product name", "0123456789", "none", "n/a",
                    "chassis serial number", "base board serial number", "0"}


def collect(root: str = "/") -> Dict[str, Any]:
    dmi = {}
    for f in DMI_FIELDS:
        v = _read_host(root, os.path.join("sys/class/dmi/id", f))
        if v and v.strip().lower() not in DMI_PLACEHOLDERS:
            dmi[f] = v
    uptime = None
    up = _read_host(root, "proc/uptime")
    if up:
        try:
            uptime = float(up.split()[0])
        except (ValueError, IndexError):
            uptime = None
    nv = _read_host(root, "proc/driver/nvidia/version")
    in_container = root not in ("", "/")
    hostname = socket.gethostname()
    if in_container:  # without --uts=host the container has its own hostname
        hostname = (_read(os.path.join(root, "etc/hostname")) or hostname).split()[0]
    return {
        "hostname": hostname,
        "fqdn": socket.getfqdn(),
        "primary_ip": _primary_ip(),
        "os": _os_release(root),
        "kernel": platform.release(),
        "uptime_s": uptime,
        "is_root": hasattr(os, "geteuid") and os.geteuid() == 0,
        "container": {"host_root": root} if in_container else None,
        "dmi": dmi,
        "nvidia_driver": nv.splitlines()[0] if nv else None,
    }
