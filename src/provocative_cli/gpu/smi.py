"""nvidia-smi collection and parsing.

Two sources, used together:

* CSV queries (``--query-gpu``, ``--query-remapped-rows``): NVIDIA's documented, stable
  interface for the core numbers;
* ``nvidia-smi -q`` text: parsed into a tree without assuming a fixed set of keys, for
  the extras that differ between driver branches (module id, ECC split by DRAM/SRAM,
  row-remap bank histogram, GPU recovery action).

Anything that is absent on a given driver is ``None`` rather than an error.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from ..runner import Runner

CORE_FIELDS = (
    "index",
    "pci.bus_id",
    "name",
    "serial",
    "uuid",
    "vbios_version",
    "temperature.gpu",
    "power.draw",
    "utilization.gpu",
    "ecc.mode.current",
    "ecc.errors.corrected.volatile.total",
    "ecc.errors.uncorrected.volatile.total",
    "ecc.errors.corrected.aggregate.total",
    "ecc.errors.uncorrected.aggregate.total",
)
REMAP_FIELDS = (
    "gpu_bus_id",
    "remapped_rows.correctable",
    "remapped_rows.uncorrectable",
    "remapped_rows.pending",
    "remapped_rows.failure",
)
_NA = {"", "n/a", "[n/a]", "[not supported]", "not supported", "[unknown error]", "unknown"}


def na(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    v = value.strip()
    return None if v.lower() in _NA else v


def to_int(value: Optional[str]) -> Optional[int]:
    v = na(value)
    if v is None:
        return None
    m = re.match(r"^-?\d+", v)
    return int(m.group(0)) if m else None


def to_float(value: Optional[str]) -> Optional[float]:
    v = na(value)
    if v is None:
        return None
    m = re.match(r"^-?\d+(?:\.\d+)?", v)
    return float(m.group(0)) if m else None


def to_bool(value: Optional[str]) -> Optional[bool]:
    v = na(value)
    if v is None:
        return None
    v = v.lower()
    if v in ("yes", "true", "1", "enabled"):
        return True
    if v in ("no", "false", "0", "disabled", "none"):
        return False
    return None


def norm_pci(bus_id: str) -> str:
    """'00000000:F4:00.0' / '0000:f4:00' / 'PCI:0000:f4:00' -> '0000:f4:00' (domain:bus:device)."""
    s = bus_id.strip().lower()
    if s.startswith("pci:"):
        s = s[4:]
    s = s.split(".")[0]
    parts = s.split(":")
    if len(parts) == 2:
        parts = ["0"] + parts
    dom, bus, dev = parts[-3], parts[-2], parts[-1]
    return f"{int(dom, 16):04x}:{int(bus, 16):02x}:{int(dev, 16):02x}"


def parse_csv(text: str, fields: Tuple[str, ...]) -> List[Dict[str, Optional[str]]]:
    rows = []
    for rec in csv.reader(io.StringIO(text), skipinitialspace=True):
        if not rec or not any(x.strip() for x in rec):
            continue
        if len(rec) != len(fields):
            raise ValueError(f"expected {len(fields)} columns, got {len(rec)}: {rec!r}")
        rows.append({f: na(v) for f, v in zip(fields, rec)})
    return rows


# --- nvidia-smi -q text ---------------------------------------------------------------

_KV = re.compile(r"^(?P<key>\S.*?)\s+:\s?(?P<val>.*)$")


def parse_q(text: str) -> Dict[str, Any]:
    """Parse ``nvidia-smi -q`` into nested dicts. Repeated keys become lists."""
    root: Dict[str, Any] = {}
    stack: List[Tuple[int, Dict[str, Any]]] = [(-1, root)]
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("="):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        line = raw.strip()
        while len(stack) > 1 and stack[-1][0] >= indent:
            stack.pop()
        parent = stack[-1][1]
        m = _KV.match(line)
        if m:
            _put(parent, m.group("key").strip(), m.group("val").strip())
        else:
            child: Dict[str, Any] = {}
            _put(parent, line, child)
            stack.append((indent, child))
    return root


def _put(d: Dict[str, Any], key: str, value: Any) -> None:
    if key in d:
        if not isinstance(d[key], list):
            d[key] = [d[key]]
        d[key].append(value)
    else:
        d[key] = value


def q_gpus(tree: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """GPU sections of a parsed -q tree, keyed by normalised PCI address."""
    out = {}
    for k, v in tree.items():
        if k.startswith("GPU ") and isinstance(v, dict):
            try:
                out[norm_pci(k[4:])] = v
            except (ValueError, IndexError):
                continue
    return out


def dig(d: Any, *path: str) -> Any:
    for p in path:
        if not isinstance(d, dict):
            return None
        d = d.get(p)
    return d


def strip_processes(text: str) -> str:
    """Remove the per-GPU 'Processes' subtree (process names can be customer-confidential)."""
    out: List[str] = []
    skip_at: Optional[int] = None
    for raw in text.splitlines():
        indent = len(raw) - len(raw.lstrip(" "))
        if skip_at is not None:
            if raw.strip() and indent <= skip_at:
                skip_at = None
            else:
                continue
        if raw.strip().startswith("Processes"):
            if ":" in raw:  # "Processes : None"
                out.append(raw)
                continue
            out.append(raw.rstrip() + "  [omitted by provocative-cli]")
            skip_at = indent
            continue
        out.append(raw)
    return "\n".join(out) + ("\n" if text.endswith("\n") else "")


# --- the per-GPU record -----------------------------------------------------------------


@dataclass
class Gpu:
    index: int
    pci: str  # normalised domain:bus:device
    bus_id: str  # as nvidia-smi prints it
    name: Optional[str] = None
    serial: Optional[str] = None
    uuid: Optional[str] = None
    module_id: Optional[int] = None  # HGX SXM slot (matches BMC "GPU_SXM_<n>")
    vbios: Optional[str] = None
    temperature_c: Optional[float] = None
    power_w: Optional[float] = None
    util_pct: Optional[float] = None
    ecc_mode: Optional[str] = None
    ecc_corrected_volatile: Optional[int] = None
    ecc_uncorrected_volatile: Optional[int] = None
    ecc_corrected_aggregate: Optional[int] = None
    ecc_uncorrected_aggregate: Optional[int] = None
    dram_uncorrectable_aggregate: Optional[int] = None
    sram_uncorrectable_aggregate: Optional[int] = None
    sram_threshold_exceeded: Optional[bool] = None
    remap_correctable: Optional[int] = None
    remap_uncorrectable: Optional[int] = None
    remap_pending: Optional[bool] = None
    remap_failure: Optional[bool] = None
    bank_histogram: Dict[str, Optional[int]] = field(default_factory=dict)
    recovery_action: Optional[str] = None
    fabric_state: Optional[str] = None  # NVLink fabric (HGX): "Completed" when ready
    fabric_status: Optional[str] = None  # "Success" when ready

    def label(self) -> str:
        slot = f" SXM{self.module_id}" if self.module_id is not None else ""
        return f"GPU{self.index}{slot} ({self.bus_id})"

    def to_dict(self) -> Dict[str, Any]:
        return dict(self.__dict__)


@dataclass
class SmiResult:
    gpus: List[Gpu]
    driver: Optional[str]
    raw_q: str  # with process names removed
    errors: List[str]


def collect(runner: Runner) -> SmiResult:
    errors: List[str] = []
    res = runner.run(
        ["nvidia-smi", "--query-gpu=" + ",".join(CORE_FIELDS), "--format=csv,noheader,nounits"]
    )
    if not res.ok:
        return SmiResult([], None, "", [res.describe_failure()])
    try:
        core = parse_csv(res.stdout, CORE_FIELDS)
    except ValueError as exc:
        return SmiResult([], None, "", [f"nvidia-smi --query-gpu: unparseable output: {exc}"])

    gpus: Dict[str, Gpu] = {}
    for r in core:
        bus = r["pci.bus_id"] or ""
        g = Gpu(
            index=to_int(r["index"]) or 0,
            pci=norm_pci(bus),
            bus_id=bus,
            name=r["name"],
            serial=None if (r["serial"] or "").strip("0") == "" else r["serial"],  # GeForce: "0"
            uuid=r["uuid"],
            vbios=r["vbios_version"],
            temperature_c=to_float(r["temperature.gpu"]),
            power_w=to_float(r["power.draw"]),
            util_pct=to_float(r["utilization.gpu"]),
            ecc_mode=r["ecc.mode.current"],
            ecc_corrected_volatile=to_int(r["ecc.errors.corrected.volatile.total"]),
            ecc_uncorrected_volatile=to_int(r["ecc.errors.uncorrected.volatile.total"]),
            ecc_corrected_aggregate=to_int(r["ecc.errors.corrected.aggregate.total"]),
            ecc_uncorrected_aggregate=to_int(r["ecc.errors.uncorrected.aggregate.total"]),
        )
        gpus[g.pci] = g

    rr = runner.run(
        ["nvidia-smi", "--query-remapped-rows=" + ",".join(REMAP_FIELDS), "--format=csv,noheader"]
    )
    if rr.ok:
        try:
            for r in parse_csv(rr.stdout, REMAP_FIELDS):
                g = gpus.get(norm_pci(r["gpu_bus_id"] or ""))
                if g is None:
                    continue
                g.remap_correctable = to_int(r["remapped_rows.correctable"])
                g.remap_uncorrectable = to_int(r["remapped_rows.uncorrectable"])
                g.remap_pending = to_bool(r["remapped_rows.pending"])
                g.remap_failure = to_bool(r["remapped_rows.failure"])
        except ValueError as exc:
            errors.append(f"nvidia-smi --query-remapped-rows: unparseable output: {exc}")
    else:
        errors.append(rr.describe_failure())

    driver = None
    q = runner.run(["nvidia-smi", "-q"], timeout=120)
    raw_q = ""
    if q.ok:
        raw_q = strip_processes(q.stdout)
        tree = parse_q(q.stdout)
        driver = tree.get("Driver Version") if isinstance(tree.get("Driver Version"), str) else None
        for pci, sec in q_gpus(tree).items():
            g = gpus.get(pci)
            if g is not None:
                _apply_q(g, sec)
    else:
        errors.append(q.describe_failure())
    return SmiResult(sorted(gpus.values(), key=lambda x: x.index), driver, raw_q, errors)


def _apply_q(g: Gpu, sec: Dict[str, Any]) -> None:
    g.module_id = to_int(sec.get("Module ID")) if isinstance(sec.get("Module ID"), str) else None
    agg = dig(sec, "ECC Errors", "Aggregate")
    if isinstance(agg, dict):
        g.dram_uncorrectable_aggregate = to_int(_s(agg.get("DRAM Uncorrectable")))
        parity = to_int(_s(agg.get("SRAM Uncorrectable Parity")))
        secded = to_int(_s(agg.get("SRAM Uncorrectable SEC-DED")))
        legacy = to_int(_s(agg.get("SRAM Uncorrectable")))
        if parity is not None or secded is not None:
            g.sram_uncorrectable_aggregate = (parity or 0) + (secded or 0)
        else:
            g.sram_uncorrectable_aggregate = legacy
        g.sram_threshold_exceeded = to_bool(_s(agg.get("SRAM Threshold Exceeded")))
    rr = sec.get("Remapped Rows")
    if isinstance(rr, dict):
        # Fill from -q only where the CSV query gave nothing (older drivers).
        if g.remap_correctable is None:
            g.remap_correctable = to_int(_s(rr.get("Correctable Error")))
        if g.remap_uncorrectable is None:
            g.remap_uncorrectable = to_int(_s(rr.get("Uncorrectable Error")))
        if g.remap_pending is None:
            g.remap_pending = to_bool(_s(rr.get("Pending")))
        if g.remap_failure is None:
            g.remap_failure = to_bool(_s(rr.get("Remapping Failure Occurred")))
        hist = rr.get("Bank Remap Availability Histogram")
        if isinstance(hist, dict):
            g.bank_histogram = {k.lower(): to_int(_s(v)) for k, v in hist.items() if isinstance(v, str)}
    ra = sec.get("GPU Recovery Action")
    if isinstance(ra, str):
        ra_v = na(ra)
        g.recovery_action = None if ra_v is None or ra_v.lower() == "none" else ra_v
    fab = sec.get("Fabric")
    if isinstance(fab, dict):
        g.fabric_state = na(_s(fab.get("State")))
        g.fabric_status = na(_s(fab.get("Status")))


def _s(v: Any) -> Optional[str]:
    return v if isinstance(v, str) else None
