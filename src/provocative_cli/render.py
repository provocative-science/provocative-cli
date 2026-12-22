"""Human-readable and JSON output."""

from __future__ import annotations

import json
import os
import sys
from typing import IO, Any, Dict, List, Optional

from .model import CheckResult, Finding, Report, Severity, Status

RAW_KEYS = {"raw_q", "mlxlink_raw", "peer_raw", "raw"}

_COLORS = {
    Severity.OK: "\033[32m",
    Severity.INFO: "\033[36m",
    Severity.WARN: "\033[33m",
    Severity.CRIT: "\033[31;1m",
}
_RESET = "\033[0m"


def use_color(stream: IO[str], disabled: bool) -> bool:
    return not disabled and hasattr(stream, "isatty") and stream.isatty() and "NO_COLOR" not in os.environ


def strip_raw(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: strip_raw(v) for k, v in obj.items() if k not in RAW_KEYS}
    if isinstance(obj, list):
        return [strip_raw(v) for v in obj]
    return obj


def dump_json(obj: Any, stream: Optional[IO[str]] = None) -> None:
    stream = stream or sys.stdout  # resolved at call time (stdout may be redirected)
    json.dump(strip_raw(obj), stream, indent=2, sort_keys=False, default=str)
    stream.write("\n")


def _sev(sev: Severity, color: bool) -> str:
    text = f"{sev.name:<4}"
    return f"{_COLORS[sev]}{text}{_RESET}" if color else text


def findings_text(findings: List[Finding], color: bool, min_sev: Severity = Severity.INFO) -> List[str]:
    lines = []
    for f in findings:
        if f.severity < min_sev:
            continue
        lines.append(f"  {_sev(f.severity, color)}  [{f.code}] {f.summary}")
        if f.action and f.severity >= Severity.WARN:
            lines.append(f"        -> {f.action}")
    return lines


def table(rows: List[List[str]], header: List[str]) -> List[str]:
    widths = [len(h) for h in header]
    for r in rows:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], len(c))
    fmt = "  ".join(f"{{:<{w}}}" for w in widths)
    out = ["  " + fmt.format(*header), "  " + fmt.format(*["-" * w for w in widths])]
    out += ["  " + fmt.format(*r) for r in rows]
    return [line.rstrip() for line in out]


def _v(x: Any) -> str:
    if x is None:
        return "-"
    if isinstance(x, bool):
        return "yes" if x else "no"
    if isinstance(x, float):
        return f"{x:g}"
    return str(x)


def gpu_table(check: CheckResult) -> List[str]:
    gpus = check.data.get("gpus") or []
    if not gpus:
        return []
    rows = []
    for g in gpus:
        rows.append([
            _v(g["index"]), _v(g.get("module_id")), _v(g.get("bus_id")), _v(g.get("serial")),
            _v(g.get("temperature_c")), _v(g.get("ecc_uncorrected_aggregate")),
            _v(g.get("ecc_corrected_aggregate")), _v(g.get("remap_uncorrectable")),
            _v(g.get("remap_pending")), _v(g.get("remap_failure")), _v(g.get("recovery_action")),
        ])
    return table(rows, ["GPU", "SXM", "BUS", "SERIAL", "TEMP", "UE(life)", "CE(life)", "REMAP-UE",
                        "PENDING", "FAILED", "RECOVERY"])


def ib_table(check: CheckResult) -> List[str]:
    ports = check.data.get("ports") or []
    if not ports:
        return []
    rows = []
    for p in ports:
        peer = p.get("peer") or {}
        where = "-"
        if peer.get("port") and (peer.get("node_type") or "").lower().startswith("switch"):
            where = f"{peer.get('node_desc') or peer.get('node_guid')} LID {peer.get('lid')} " \
                    f"port {peer.get('port')} ({peer.get('port_label')})"
        elif peer.get("port"):
            where = f"host adapter {peer.get('node_desc') or peer.get('node_guid')} (back-to-back)"
            pc = peer.get("counters") or {}
            if pc:
                where += f" downed={pc.get('LinkDownedCounter', '-')}"
        rows.append([
            p["name"], _v(p.get("port_guid")), f"{_v(p.get('state'))}/{_v(p.get('phys_state'))}",
            _v(p.get("rate")), _v((p.get("counters") or {}).get("link_downed")), where,
        ])
    return table(rows, ["PORT", "PORT GUID", "STATE", "RATE", "DOWNED", "SWITCH PORT (far end)"])


def cpu_table(check: CheckResult) -> List[str]:
    from .cpu.health import TABLE_HEADER, table_rows

    return table(table_rows(check), TABLE_HEADER)


def nvlink_tables(check: CheckResult) -> List[str]:
    from .gpu.nvlink import gpu_rows, link_rows

    rows, header = gpu_rows(check.data)
    if not rows:
        return []
    out = table(rows, header)
    rows, header = link_rows(check.data)
    return out + ([""] + table(rows, header) if rows else [])


def report_text(report: Report, stream: Optional[IO[str]] = None, color: bool = False,
                show_tables: bool = True) -> None:
    stream = stream or sys.stdout
    h = report.host
    w = stream.write
    dmi = h.get("dmi") or {}
    ident = " ".join(x for x in (dmi.get("sys_vendor"), dmi.get("product_name")) if x)
    w(f"provocative-cli {report.tool_version}  {report.collected_at}\n")
    w(f"host {h.get('hostname')}  ip {h.get('primary_ip') or '-'}  {ident}"
      + (f"  serial {dmi['product_serial']}" if dmi.get("product_serial") else "") + "\n")
    if not h.get("is_root"):
        w("note: not running as root; switch-side IB reads, mlxlink and some logs need sudo\n")
    for c in report.checks:
        w(f"\n[{c.name}] {c.status.value}" + (f" - {c.note}" if c.note else "") + "\n")
        if show_tables and c.name == "nvlink":  # also when the sample failed: the state was read
            for line in nvlink_tables(c):
                w(line + "\n")
        elif show_tables and c.status == Status.RAN:
            for line in (gpu_table(c) if c.name == "gpu" else ib_table(c) if c.name == "ib"
                         else cpu_table(c) if c.name == "cpu" else []):
                w(line + "\n")
        lines = findings_text(sorted(c.findings, key=lambda f: -int(f.severity)), color)
        if lines:
            w("\n" if show_tables else "")
            for line in lines:
                w(line + "\n")
        elif c.status == Status.RAN:
            w("  OK    nothing to report\n")
    worst = report.worst
    w(f"\nresult: {_sev(worst, color).strip()}")
    if worst >= Severity.WARN:
        w("  - run `sudo provocative bundle` and send the file to your provider")
    w("\n")


def severity_from_name(name: Optional[str]) -> Severity:
    return Severity[name.upper()] if name else Severity.INFO


def as_report_dict(report: Report) -> Dict[str, Any]:
    return strip_raw(report.to_dict())
