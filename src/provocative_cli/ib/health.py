"""InfiniBand checks: port state, error counters, optics, and the switch port at the far end."""

from __future__ import annotations

import collections
import glob
import os
import re
from typing import Any, Dict, List, Optional

from ..logs import KernelLog
from ..model import CheckResult, Finding, Severity, Status
from ..runner import Runner
from . import parse, peer, sysfs

NO_ISSUE = ("no issue was observed", "no issue observed")
RX_MARGIN_DB = 1.0  # warn when a lane is within this many dB of the module's low alarm
LANE_SPREAD_DB = 3.0


def check(
    runner: Runner,
    klog: Optional[KernelLog],
    selector: Optional[str] = None,
    with_peer: bool = True,
    with_mlxlink: bool = True,
    sysfs_root: str = "/sys",
) -> CheckResult:
    ports = sysfs.discover(sysfs_root)
    ib_ports = [p for p in ports if p.is_ib]
    if selector:
        chosen = sysfs.find(ports, selector)
        if not chosen:
            known = ", ".join(sorted({p.name for p in ports})) or "none"
            return CheckResult("ib", Status.ERROR, note=f"no IB port matches {selector!r} (ports: {known})")
        ib_ports = chosen
    if not ib_ports:
        return CheckResult("ib", Status.SKIPPED, note="no InfiniBand ports on this host",
                           data={"other_rdma_ports": [p.to_dict() for p in ports]})

    findings: List[Finding] = []
    port_data: List[Dict[str, Any]] = []
    umad = umad_available(sysfs_root)
    # Compare a port's speed only with ports of the same adapter model (hca_type + PSID): a
    # host can mix 4X NDR GPU rails with a 2X storage/front-end adapter on purpose.
    def model(port: sysfs.IbPort) -> tuple:
        return (port.hca_type, port.board_id)

    rates_by_model: Dict[tuple, collections.Counter] = collections.defaultdict(collections.Counter)
    for port in ib_ports:
        if port.state == "ACTIVE" and port.rate:
            rates_by_model[model(port)][port.rate] += 1
    # The same small link_downed count on (nearly) every port of one adapter model: a reboot of
    # this host or of whatever is at the far end, or link training at boot. Not flapping.
    boot_like: set = set()
    by_model: Dict[tuple, List[sysfs.IbPort]] = collections.defaultdict(list)
    for port in ib_ports:
        by_model[model(port)].append(port)
    for group in by_model.values():
        downs = collections.Counter(port.counters.get("link_downed") for port in group)
        for n, k in downs.items():
            if n and n <= 2 and k >= 3 and k >= 0.75 * len(group):
                boot_like |= {port.name for port in group if port.counters.get("link_downed") == n}

    for p in ib_ports:
        who = p.name
        ev = {"ca": p.ca, "port": p.port, "netdevs": p.netdevs, "pci": p.pci, "port_guid": p.port_guid}
        entry: Dict[str, Any] = p.to_dict()

        if p.state in ("INIT", "ARMED") and (p.phys_state or "").lower() == "linkup":
            findings.append(Finding(
                Severity.CRIT, "IB-PORT-NO-SM", who,
                f"{who}: physical link is up but the port is {p.state}: no subnet manager has "
                "activated it",
                "Check that a subnet manager runs on this InfiniBand fabric (switch SM, UFM or "
                "opensm). Until one does, the port carries no traffic.",
                dict(ev, state=p.state, phys_state=p.phys_state)))
        elif p.state != "ACTIVE":
            hint = ("no signal from the far end: cable, transceiver or switch port"
                    if (p.phys_state or "").lower() == "polling" else "link not up")
            findings.append(Finding(
                Severity.CRIT, "IB-PORT-DOWN", who,
                f"{who}: state {p.state}, physical {p.phys_state} ({hint})",
                "Collect a bundle and contact your provider with the port GUID.",
                dict(ev, state=p.state, phys_state=p.phys_state)))
        elif (sum(rates_by_model[model(p)].values()) > 1
              and p.rate != rates_by_model[model(p)].most_common(1)[0][0]):
            common_rate = rates_by_model[model(p)].most_common(1)[0][0]
            findings.append(Finding(
                Severity.WARN, "IB-PORT-DEGRADED", who,
                f"{who}: running at {p.rate}; the other ports of the same adapter model run at {common_rate}",
                "A lane or speed downgrade usually means a marginal cable or transceiver.",
                dict(ev, rate=p.rate, expected=common_rate)))

        findings.extend(_counter_findings(p, who, ev, boot_like=p.name in boot_like))
        if with_mlxlink and p.pci:
            tool = parse.link_tool(runner)
            if tool:
                res = runner.run([tool, "-d", p.pci, "-m", "-e", "-c"], timeout=90)
                entry["mlxlink_cmd"] = " ".join(res.argv)
                entry["mlxlink_raw"] = parse.strip_ansi(res.stdout)
                if res.stdout.strip():
                    ml = parse.parse_mlxlink(res.stdout)
                    entry["mlxlink"] = ml.to_dict()
                    host_optics = _optics_findings(ml, who, "host", ev)
                    for f in host_optics:  # the PHY view of the same boot-time downs
                        if (f.code == "IB-HOST-LINK-DOWN-COUNTER" and p.name in boot_like
                                and (f.evidence.get("link_down_counter") or 0) <= 2):
                            f.severity = Severity.INFO
                            f.summary += " (same as the other rails of this adapter type: not flapping)"
                    findings.extend(host_optics)
                if not res.ok:
                    entry["mlxlink_error"] = res.describe_failure()
            else:
                entry["mlxlink_error"] = "neither mlxlink (NVIDIA MFT) nor mstlink (mstflint) installed"
        if with_peer and p.state == "ACTIVE" and not umad:
            entry["peer_skipped"] = "ib_umad kernel module not loaded (no /sys/class/infiniband_mad/umad*)"
        elif with_peer and p.state == "ACTIVE":
            pr = peer.probe(runner, p.ca, p.port, with_mlxlink=with_mlxlink)
            entry["peer"] = pr.to_dict()
            entry["peer_raw"] = pr.raw
            findings.extend(_peer_findings(pr, who, ev, host_counters=p.counters))
        if klog is not None:
            events = link_log_events(klog, p)
            entry["kernel_link_events"] = events
            if events:
                findings.append(Finding(
                    Severity.INFO, "IB-KERNEL-LINK-EVENTS", who,
                    f"{who}: {len(events)} link-related kernel message(s) since "
                    f"{klog.since:%Y-%m-%d %H:%MZ}, last {events[-1]['ts']}",
                    "Timestamps of host-side link events; compare with the switch-side counters.",
                    dict(ev, first=events[0]["ts"], last=events[-1]["ts"])))
        port_data.append(entry)

    if with_peer and not umad:
        findings.append(Finding(
            Severity.INFO, "IB-NO-UMAD", "ib",
            "switch-side reads skipped: the ib_umad kernel module is not loaded "
            "(no /sys/class/infiniband_mad/umad*)",
            "`sudo modprobe ib_umad` enables them. That changes the host, so on a shared or "
            "production machine ask its owner first.", {}))
    missing = [t for t in ("smpquery", "perfquery") if not runner.has(t)]
    if parse.link_tool(runner) is None:
        missing.append("mlxlink/mstlink")
    note = ("not installed: " + ", ".join(missing)) if missing else ""
    return CheckResult("ib", Status.RAN, findings, {"ports": port_data}, note=note)


def umad_available(sysfs_root: str = "/sys") -> bool:
    """MAD access (smpquery, perfquery, sminfo, in-band mlxlink) needs ib_umad's devices."""
    return bool(glob.glob(os.path.join(sysfs_root, "class/infiniband_mad/umad*")))


def _counter_findings(p: sysfs.IbPort, who: str, ev: Dict[str, Any],
                      boot_like: bool = False) -> List[Finding]:
    out: List[Finding] = []
    c = p.counters
    for key, code, what in (
        ("link_downed", "IB-LINK-DOWNED", "link went down"),
        ("link_error_recovery", "IB-LINK-ERROR-RECOVERY", "link retrained after errors"),
    ):
        n = c.get(key)
        if n:
            sat = " (counter saturates at 255; the real number may be higher)" if n >= 255 else ""
            if key == "link_downed" and boot_like:
                out.append(Finding(
                    Severity.INFO, code, who,
                    f"{who}: link went down {n} time(s), the same as the other rails of this adapter "
                    "type: usually a reboot of this host or of the far end, not flapping", "",
                    dict(ev, counter=key, value=n)))
                continue
            out.append(Finding(
                Severity.WARN, code, who,
                f"{who}: {what} {n} time(s) since the counters were last cleared{sat}",
                "Intermittent link: send the bundle (it includes the switch-side port) to your provider.",
                dict(ev, counter=key, value=n)))
    for key in ("symbol_error", "port_rcv_errors", "local_link_integrity_errors",
                "excessive_buffer_overrun_errors"):
        n = c.get(key)
        if n:
            out.append(Finding(Severity.INFO, "IB-ERRORS-" + key.upper().replace("_", "-"), who,
                               f"{who}: {key} = {n}", "", dict(ev, counter=key, value=n)))
    return out


def _optics_findings(ml: parse.Mlxlink, who: str, side: str, ev: Dict[str, Any]) -> List[Finding]:
    out: List[Finding] = []
    tag = "IB-HOST" if side == "host" else "IB-PEER"
    label = "host side" if side == "host" else "switch side"
    rec = ml.get("Recommendation")
    if rec and not rec.strip().lower().rstrip(".").startswith(NO_ISSUE):
        out.append(Finding(Severity.WARN, f"{tag}-MLXLINK-RECOMMENDATION", who,
                           f"{who} ({label}): mlxlink recommends: {rec}", "",
                           dict(ev, recommendation=rec)))
    ldc = ml.int("Link Down Counter")
    if ldc:
        out.append(Finding(Severity.WARN, f"{tag}-LINK-DOWN-COUNTER", who,
                           f"{who} ({label}): PHY link-down counter {ldc}", "",
                           dict(ev, link_down_counter=ldc,
                                since_clear_min=ml.get("Time Since Last Clear [Min]"))))
    eff = ml.int("Effective Physical Errors")
    if eff:
        out.append(Finding(Severity.WARN, f"{tag}-EFFECTIVE-ERRORS", who,
                           f"{who} ({label}): {eff} post-FEC physical errors "
                           f"(effective BER {ml.get('Effective Physical BER')})", "",
                           dict(ev, effective_errors=eff, effective_ber=ml.get("Effective Physical BER"),
                                raw_ber=ml.get("Raw Physical BER"))))
    rx, rng = ml.lanes("Rx Power Current [dBm]")
    if rx and rng:
        low = rng[0]
        worst = min(rx)
        if worst < low:
            out.append(Finding(Severity.CRIT, f"{tag}-RX-POWER-LOW", who,
                               f"{who} ({label}): receive power {worst:.2f} dBm is below the module's "
                               f"alarm threshold {low:.2f} dBm",
                               "Clean/replace the fibre or transceiver.", dict(ev, rx_dbm=rx, alarm=rng)))
        elif worst < low + RX_MARGIN_DB:
            out.append(Finding(Severity.WARN, f"{tag}-RX-POWER-MARGINAL", who,
                               f"{who} ({label}): receive power {worst:.2f} dBm is within "
                               f"{RX_MARGIN_DB:.0f} dB of the alarm threshold {low:.2f} dBm", "",
                               dict(ev, rx_dbm=rx, alarm=rng)))
        if max(rx) - worst > LANE_SPREAD_DB:
            out.append(Finding(Severity.INFO, f"{tag}-RX-LANE-SPREAD", who,
                               f"{who} ({label}): receive power differs by {max(rx) - worst:.1f} dB "
                               "between lanes", "", dict(ev, rx_dbm=rx)))
    temp, trng = ml.lanes("Temperature [C]")
    if temp and trng and temp[0] >= trng[1] - 5:
        out.append(Finding(Severity.WARN, f"{tag}-MODULE-HOT", who,
                           f"{who} ({label}): transceiver at {temp[0]:.0f} C (limit {trng[1]:.0f} C)", "",
                           dict(ev, temperature_c=temp[0], limit=trng)))
    return out


# Switch-side link-down counters run since the switch last cleared them, so host reboots and
# old maintenance add to them. When the host's own counter (since driver load) is zero, a
# non-zero switch count is history, not a live flap: report it as INFO.
_HOST_EQUIVALENT = {"LinkDownedCounter": "link_downed", "LinkErrorRecoveryCounter": "link_error_recovery"}
_HISTORY_NOTE = (" (the host saw none since its counters were last cleared: probably earlier reboots or "
                 "maintenance; compare two readings over time)")


def _peer_findings(pr: peer.Peer, who: str, ev: Dict[str, Any],
                   host_counters: Optional[Dict[str, int]] = None) -> List[Finding]:
    host_counters = host_counters or {}
    out: List[Finding] = []
    if pr.port is None:
        if pr.errors:
            out.append(Finding(Severity.INFO, "IB-PEER-UNKNOWN", who,
                               f"{who}: could not identify the switch port: {pr.errors[0]}",
                               "Re-run with sudo, with infiniband-diags installed."))
        return out
    ev = dict(ev, peer=pr.location, peer_guid=pr.node_guid, peer_lid=pr.lid, peer_port=pr.port)
    c = pr.counters
    for key, sev in (("LinkDownedCounter", Severity.WARN), ("LinkErrorRecoveryCounter", Severity.WARN),
                     ("SymbolErrorCounter", Severity.INFO), ("PortRcvErrors", Severity.INFO),
                     ("LocalLinkIntegrityErrors", Severity.INFO)):
        n = c.get(key)
        if n:
            code = "IB-PEER-" + re.sub(r"(?<!^)(?=[A-Z])", "-", key).upper()
            note = ""
            if sev == Severity.WARN and host_counters.get(_HOST_EQUIVALENT.get(key, ""), None) == 0:
                sev, note = Severity.INFO, _HISTORY_NOTE
            out.append(Finding(sev, code, who,
                               f"{who}: switch port {pr.location} {key} = {n}"
                               + (" (saturated)" if n >= 255 and "Link" in key else "") + note,
                               "Switch-side view of the same link; counters run since the switch last "
                               "cleared them.", dict(ev, counter=key, value=n)))
    if pr.mlxlink is not None:
        optics = _optics_findings(pr.mlxlink, who, "peer", ev)
        if host_counters.get("link_downed", None) == 0:
            for f in optics:
                if f.code == "IB-PEER-LINK-DOWN-COUNTER":
                    f.severity, f.summary = Severity.INFO, f.summary + _HISTORY_NOTE
        out.extend(optics)
    return out


_LINK_WORDS = re.compile(
    r"link (is )?(down|up)|link becomes ready|carrier|port (state|module)|module event|"
    r"cable (plugged|unplugged)|lost|PHY|retrain", re.I)


def link_log_events(klog: KernelLog, p: sysfs.IbPort) -> List[Dict[str, str]]:
    keys = [k for k in [p.ca, p.pci] + p.netdevs if k]
    out = []
    for ln in klog.lines:
        if any(k in ln.text for k in keys) and _LINK_WORDS.search(ln.text):
            out.append({"ts": ln.iso(), "text": ln.text.strip()[:300]})
    return out
