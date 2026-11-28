"""InfiniBand port inventory and counters from /sys/class/infiniband (no tools, no root)."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

# PortCounters exposed by the kernel; link_downed and link_error_recovery are 8-bit in
# the IB spec and saturate at 255.
COUNTERS = (
    "link_downed",
    "link_error_recovery",
    "symbol_error",
    "port_rcv_errors",
    "port_rcv_remote_physical_errors",
    "port_rcv_switch_relay_errors",
    "port_xmit_discards",
    "port_xmit_constraint_errors",
    "port_rcv_constraint_errors",
    "local_link_integrity_errors",
    "excessive_buffer_overrun_errors",
    "VL15_dropped",
    "port_xmit_wait",
)
SATURATING = {"link_downed": 255, "link_error_recovery": 255}


def _read(path: str) -> Optional[str]:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read().strip()
    except OSError:
        return None


def guid_from_colons(text: Optional[str]) -> Optional[str]:
    """'0002:c903:00a0:117c' -> '0x0002c90300a0117c'."""
    if not text:
        return None
    hexs = text.replace(":", "").lower()
    return "0x" + hexs[-16:] if re.fullmatch(r"[0-9a-f]{16,32}", hexs) else None


def norm_guid(text: str) -> str:
    """Accept 0x-prefixed, colon-separated or bare hex GUIDs; return '0x' + 16 hex digits."""
    s = text.strip().lower().replace(":", "")
    if s.startswith("0x"):
        s = s[2:]
    if not re.fullmatch(r"[0-9a-f]{1,16}", s):
        raise ValueError(f"not a GUID: {text!r}")
    return "0x" + s.rjust(16, "0")


def _state(text: Optional[str]) -> Optional[str]:
    # "4: ACTIVE" -> "ACTIVE"; "5: LinkUp" -> "LinkUp"
    if not text:
        return None
    return text.split(":", 1)[1].strip() if ":" in text else text


def _int(text: Optional[str]) -> Optional[int]:
    if text is None:
        return None
    try:
        return int(text, 0)
    except ValueError:
        return None


@dataclass
class IbPort:
    ca: str
    port: int
    link_layer: Optional[str]
    state: Optional[str]
    phys_state: Optional[str]
    rate: Optional[str]
    lid: Optional[int]
    sm_lid: Optional[int]
    port_guid: Optional[str]
    node_guid: Optional[str]
    pci: Optional[str]
    netdevs: List[str] = field(default_factory=list)
    fw_ver: Optional[str] = None
    board_id: Optional[str] = None
    hca_type: Optional[str] = None
    counters: Dict[str, int] = field(default_factory=dict)
    hw_counters: Dict[str, int] = field(default_factory=dict)

    @property
    def name(self) -> str:
        nd = f" ({','.join(self.netdevs)})" if self.netdevs and self.netdevs != [self.ca] else ""
        return f"{self.ca}/{self.port}{nd}"

    @property
    def is_ib(self) -> bool:
        return (self.link_layer or "").lower() == "infiniband"

    def to_dict(self) -> Dict[str, Any]:
        d = dict(self.__dict__)
        d["name"] = self.name
        return d


def discover(sysfs_root: str = "/sys") -> List[IbPort]:
    base = os.path.join(sysfs_root, "class/infiniband")
    try:
        cas = sorted(os.listdir(base))
    except OSError:
        return []
    ports: List[IbPort] = []
    for ca in cas:
        cdir = os.path.join(base, ca)
        dev = os.path.join(cdir, "device")
        pci = os.path.basename(os.path.realpath(dev)) if os.path.exists(dev) else None
        if pci and not re.fullmatch(r"[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]", pci):
            pci = None
        try:
            netdevs = sorted(os.listdir(os.path.join(dev, "net")))
        except OSError:
            netdevs = []
        try:
            pnums = sorted(int(p) for p in os.listdir(os.path.join(cdir, "ports")) if p.isdigit())
        except OSError:
            pnums = []
        for pn in pnums:
            pdir = os.path.join(cdir, "ports", str(pn))
            counters = {}
            for c in COUNTERS:
                v = _int(_read(os.path.join(pdir, "counters", c)))
                if v is not None:
                    counters[c] = v
            hw = {}
            hdir = os.path.join(pdir, "hw_counters")
            try:
                for name in sorted(os.listdir(hdir)):
                    v = _int(_read(os.path.join(hdir, name)))
                    if v is not None:
                        hw[name] = v
            except OSError:
                pass
            ports.append(IbPort(
                ca=ca,
                port=pn,
                link_layer=_read(os.path.join(pdir, "link_layer")),
                state=_state(_read(os.path.join(pdir, "state"))),
                phys_state=_state(_read(os.path.join(pdir, "phys_state"))),
                rate=_read(os.path.join(pdir, "rate")),
                lid=_int(_read(os.path.join(pdir, "lid"))),
                sm_lid=_int(_read(os.path.join(pdir, "sm_lid"))),
                port_guid=guid_from_colons(_read(os.path.join(pdir, "gids", "0"))),
                node_guid=guid_from_colons(_read(os.path.join(cdir, "node_guid"))),
                pci=pci,
                netdevs=netdevs,
                fw_ver=_read(os.path.join(cdir, "fw_ver")),
                board_id=_read(os.path.join(cdir, "board_id")),
                hca_type=_read(os.path.join(cdir, "hca_type")),
                counters=counters,
                hw_counters=hw,
            ))
    return ports


def find(ports: List[IbPort], selector: str) -> List[IbPort]:
    """Select ports by CA name, netdev name, PCI address, port GUID or CA/port."""
    sel = selector.strip()
    out = []
    try:
        guid = norm_guid(sel) if re.fullmatch(r"(0x)?[0-9a-fA-F:]{8,}", sel) else None
    except ValueError:
        guid = None
    for p in ports:
        by_name = sel in (p.ca, f"{p.ca}/{p.port}", p.pci) or sel in p.netdevs
        by_guid = guid is not None and guid in (p.port_guid, p.node_guid)
        if by_name or by_guid:
            out.append(p)
    return out
