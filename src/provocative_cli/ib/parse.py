"""Parsers for mlxlink, perfquery and smpquery output."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_DOTTED = re.compile(r"^\s*(?P<key>[A-Za-z][A-Za-z0-9 _/#()\-]*?):\.{2,}\s*(?P<val>.*)$")


def strip_ansi(text: str) -> str:
    """mstlink/mlxlink colour their output even when it is not a terminal."""
    return _ANSI.sub("", text)


def parse_dotted(text: str) -> Dict[str, str]:
    """perfquery / smpquery style 'Key:..........value' lines."""
    out: Dict[str, str] = {}
    for line in text.splitlines():
        m = _DOTTED.match(line)
        if m:
            out[m.group("key").strip()] = m.group("val").strip()
    return out


def dotted_int(d: Dict[str, str], key: str) -> Optional[int]:
    v = d.get(key)
    if v is None:
        return None
    try:
        return int(v, 0)
    except ValueError:
        return None


# --- mlxlink ------------------------------------------------------------------------------


@dataclass
class Mlxlink:
    sections: Dict[str, Dict[str, str]] = field(default_factory=dict)

    def get(self, key: str) -> Optional[str]:
        for sec in self.sections.values():
            if key in sec:
                v = sec[key]
                return None if v in ("N/A", "") else v
        return None

    def int(self, key: str) -> Optional[int]:
        v = self.get(key)
        if v is None:
            return None
        try:
            return int(v.split()[0])
        except ValueError:
            return None

    def float(self, key: str) -> Optional[float]:
        v = self.get(key)
        if v is None:
            return None
        try:
            return float(v.split()[0])
        except ValueError:
            return None

    def lanes(self, key: str) -> Tuple[List[float], Optional[Tuple[float, float]]]:
        """'1.199,1.126,1.106,1.143 [-5.003..5]' -> ([1.199, ...], (-5.003, 5.0))."""
        v = self.get(key)
        if v is None:
            return [], None
        rng = None
        m = re.search(r"\[(-?[\d.]+)\.\.(-?[\d.]+)\]", v)
        if m:
            rng = (float(m.group(1)), float(m.group(2)))
            v = v[: m.start()]
        vals = []
        for part in v.split(","):
            try:
                vals.append(float(part.strip()))
            except ValueError:
                continue
        return vals, rng

    def to_dict(self) -> Dict[str, Dict[str, str]]:
        return self.sections


def parse_mlxlink(text: str) -> Mlxlink:
    text = _ANSI.sub("", text)
    out = Mlxlink()
    current = "General"
    lines = text.splitlines()
    for i, raw in enumerate(lines):
        line = raw.rstrip()
        if not line.strip():
            continue
        nxt = lines[i + 1].strip() if i + 1 < len(lines) else ""
        if nxt and set(nxt) == {"-"} and ":" not in line:
            current = line.strip()
            out.sections.setdefault(current, {})
            continue
        if set(line.strip()) == {"-"}:
            continue
        if ":" in line:
            k, v = line.split(":", 1)
            out.sections.setdefault(current, {})[k.strip()] = v.strip()
    return out


# --- which link tool -------------------------------------------------------------------------

# NVIDIA MFT's mlxlink, or mstlink from the open-source mstflint package (same options for
# host-side reads; in-band switch access may need MFT).
LINK_TOOLS = ("mlxlink", "mstlink")


def link_tool(runner: object) -> Optional[str]:
    for t in LINK_TOOLS:
        if runner.has(t):  # type: ignore[attr-defined]
            return t
    return None


# --- switch port numbering ------------------------------------------------------------------

# Quantum-2 (NDR) switches expose two IB ports per OSFP cage; mlxlink addresses them as
# "<cage>" and "<cage>/2". Device id 0xd2f2 = 54002 (Quantum-2).
TWIN_PORT_DEVIDS = {0xD2F2}


def mlxlink_port_arg(port: int, devid: Optional[int]) -> str:
    if devid in TWIN_PORT_DEVIDS:
        cage = (port + 1) // 2
        return str(cage) if port % 2 == 1 else f"{cage}/2"
    return str(port)


def cage_label(port: int, devid: Optional[int]) -> str:
    if devid in TWIN_PORT_DEVIDS:
        cage = (port + 1) // 2
        return f"cage {cage} receptacle {1 if port % 2 == 1 else 2}"
    return f"port {port}"
