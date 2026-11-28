"""Xid events from the kernel log, mapped to GPUs and to NVIDIA's catalog."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from ..logs import LogLine
from .smi import Gpu, norm_pci
from .xid_catalog import XID

_XID = re.compile(r"NVRM: Xid \((?P<pci>PCI:[0-9A-Fa-f:.]+)\): (?P<xid>\d+), (?P<rest>.*)$")
_PID = re.compile(r"^pid=(?P<pid>'?[^,]*?'?), name=(?P<name>.*?), (?P<msg>.*)$")

# Friendlier names where the catalog's "description" column is a sentence.
_NAME_OVERRIDES = {
    171: "Uncorrectable DRAM (HBM) error detail",
    172: "Uncorrectable SRAM error detail",
}

# What NVIDIA's action classes mean, in one line each (paraphrased from the catalog's
# "Resolution Action" definitions; the catalog is authoritative).
ACTION_TEXT = {
    "IGNORE": "no action required",
    "RESTART_APP": "restart the affected application",
    "RESET_GPU": "reset the GPU (or reboot) before reuse",
    "RESET_GPU_DEFERRED": "reset the GPU at the next convenient point (row remap activates on reset)",
    "RESTART_BM": "reboot the server",
    "CONTACT_SUPPORT": "contact your provider",
    "REPORT_ISSUE": "report to your provider",
    "XID_154": "follow the recovery action in the accompanying Xid 154",
    "XID_154_EVAL": "follow the accompanying Xid 154 if present, otherwise restart the application",
    "WORKFLOW_XID_DBE": ("uncorrectable memory error: drain, reset the GPU; "
                         "DRAM errors also go to your provider"),
    "WORKFLOW_XID_171": "drain affected work, reset the GPU; contact your provider",
    "UPDATE_SWFW": "update driver/firmware to the provider-supported version",
    "INVESTIGATE_SW": "likely an application or software issue",
}


@dataclass
class XidEvent:
    ts: Optional[str]
    pci: str
    xid: int
    message: str
    pid: Optional[str] = None
    gpu_index: Optional[int] = None
    gpu_serial: Optional[str] = None
    module_id: Optional[int] = None

    @property
    def mnemonic(self) -> str:
        return XID.get(self.xid, ("UNKNOWN", "", "", ""))[0]

    @property
    def name(self) -> str:
        if self.xid in _NAME_OVERRIDES:
            return _NAME_OVERRIDES[self.xid]
        return XID.get(self.xid, ("", "not in NVIDIA catalog", "", ""))[1]

    @property
    def action(self) -> str:
        return XID.get(self.xid, ("", "", "", ""))[2]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ts": self.ts,
            "pci": self.pci,
            "xid": self.xid,
            "mnemonic": self.mnemonic,
            "name": self.name,
            "nvidia_action": self.action,
            "message": self.message,
            "pid": self.pid,
            "gpu_index": self.gpu_index,
            "gpu_serial": self.gpu_serial,
            "module_id": self.module_id,
        }


def parse(lines: List[LogLine], gpus: List[Gpu], keep_process_names: bool = False) -> List[XidEvent]:
    by_pci = {g.pci: g for g in gpus}
    events: List[XidEvent] = []
    for ln in lines:
        m = _XID.search(ln.text)
        if not m:
            continue
        try:
            pci = norm_pci(m.group("pci"))
        except (ValueError, IndexError):
            continue
        rest = m.group("rest").strip()
        pid = None
        pm = _PID.match(rest)
        if pm:
            pid = pm.group("pid").strip("'")
            name = pm.group("name")
            msg = pm.group("msg")
            if keep_process_names:
                msg = f"[process {name}] {msg}"
        else:
            msg = rest
        g = by_pci.get(pci)
        events.append(
            XidEvent(
                ts=ln.iso() if ln.ts else None,
                pci=pci,
                xid=int(m.group("xid")),
                message=msg,
                pid=pid,
                gpu_index=g.index if g else None,
                gpu_serial=g.serial if g else None,
                module_id=g.module_id if g else None,
            )
        )
    return events


def summarize(events: List[XidEvent]) -> List[Dict[str, Any]]:
    """One row per (GPU, Xid): count, first and last time."""
    rows: Dict[tuple, Dict[str, Any]] = {}
    for e in events:
        key = (e.pci, e.xid)
        r = rows.setdefault(
            key,
            {
                "pci": e.pci,
                "gpu_index": e.gpu_index,
                "gpu_serial": e.gpu_serial,
                "module_id": e.module_id,
                "xid": e.xid,
                "name": e.name,
                "nvidia_action": e.action,
                "count": 0,
                "first": e.ts,
                "last": e.ts,
                "last_message": e.message,
            },
        )
        r["count"] += 1
        if e.ts and (r["first"] is None or e.ts < r["first"]):
            r["first"] = e.ts
        if e.ts and (r["last"] is None or e.ts >= r["last"]):
            r["last"] = e.ts
            r["last_message"] = e.message
    return sorted(rows.values(), key=lambda r: (r["gpu_index"] is None, r["gpu_index"], r["xid"]))
