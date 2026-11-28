"""A paste-ready support message built from a Report (for Slack, email or a ticket)."""

from __future__ import annotations

from typing import List, Optional

from .model import Report, Severity


def render(report: Report, bundle: Optional[str] = None, sha256: Optional[str] = None) -> str:
    h = report.host
    dmi = h.get("dmi") or {}
    lines: List[str] = []
    ident = ", ".join(x for x in (
        f"host {h.get('hostname')}",
        f"IP {h['primary_ip']}" if h.get("primary_ip") else None,
        " ".join(x for x in (dmi.get("sys_vendor"), dmi.get("product_name")) if x) or None,
        f"serial {dmi['product_serial']}" if dmi.get("product_serial") else None,
    ) if x)
    lines.append(f"*Health report* — {ident}")
    lines.append(f"Collected {report.collected_at} with provocative-cli {report.tool_version}"
                 + ("" if h.get("is_root") else " (not as root: some data missing)"))
    serious = [f for f in report.findings if f.severity >= Severity.WARN]
    if not serious:
        lines.append("No warnings or critical findings.")
    for f in serious:
        lines.append(f"• [{f.severity.name}] {f.summary}")
        ev = f.evidence
        ids = []
        for k in ("serial", "module_id", "bus_id", "port_guid", "peer"):
            if ev.get(k) not in (None, "", []):
                ids.append(f"{k}={ev[k]}")
        if ids:
            lines.append("    " + ", ".join(ids))
    info = [f for f in report.findings if f.severity == Severity.INFO]
    if info:
        lines.append(f"({len(info)} informational finding(s) in the bundle)")
    if bundle:
        lines.append(f"Bundle: {bundle}" + (f" (sha256 {sha256})" if sha256 else ""))
    return "\n".join(lines) + "\n"
