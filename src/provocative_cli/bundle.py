"""Support bundle: one .tar.gz with the report, every planned capture, and a capture report.

What can go in is the plan in :mod:`capture` (``provocative bundle --plan`` prints it). Nothing
in here stops on a failure: an item that cannot be captured is recorded as missing, with the
reason, and the bundle is still written. Deliberately left out: process names (unless
--keep-process-names), environment variables, user files, network configuration and kernel-log
lines unrelated to GPUs, InfiniBand, PCIe or machine checks (unless --full-kernel-log).
"""

from __future__ import annotations

import contextlib
import datetime as dt
import glob
import hashlib
import io
import json
import os
import re
import tarfile
import tempfile
import time
from typing import Any, Dict, List, Optional, Tuple

from . import __version__, capture, logs
from .capture import CAPTURED, MISSING, PARTIAL, SKIPPED, Ledger
from .ib import sysfs as ib_sysfs
from .model import Report, Status
from .render import strip_raw
from .runner import Runner


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("_")


def _read(path: str) -> Optional[str]:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read().strip()
    except OSError:
        return None


def context(runner: Runner, report: Optional[Report], sysfs_root: str = "/sys",
            window: Optional[dt.timedelta] = None, **flags: Any) -> Dict[str, Any]:
    """Facts that decide which planned items apply on this host."""
    gpu = report.check("gpu") if report else None
    gpu_present = runner.has("nvidia-smi")
    if gpu is not None:
        gpu_present = gpu_present or bool(gpu.data.get("pci_gpus")) or bool(gpu.data.get("gpus"))
    ports = [p for p in ib_sysfs.discover(sysfs_root) if p.is_ib]
    from .ib.health import umad_available
    klog = report.kernel_log if report else None
    since = klog.since if klog is not None else (
        dt.datetime.now(dt.timezone.utc) - (window or dt.timedelta(days=7)))
    ctx = {
        "gpu_present": gpu_present,
        "ib_present": bool(ports),
        "ib_ports": len(ports),
        "umad": umad_available(sysfs_root),
        "since_local": since.astimezone().strftime("%Y-%m-%d %H:%M:%S"),
    }
    ctx.update(flags)
    return ctx


def _gpu_derived(ledger: Ledger, runner: Runner, report: Report, ctx: Dict[str, Any]) -> None:
    gpu = report.check("gpu")
    title_q = "full nvidia-smi -q (process names removed)"
    if gpu is None or gpu.status == Status.SKIPPED or not ctx.get("gpu_present"):
        ledger.add("gpu/nvidia-smi-q.txt", title_q, "gpu", SKIPPED, reason="no NVIDIA GPU found")
    else:
        why = "; ".join(gpu.data.get("errors") or []) or gpu.note or "nvidia-smi -q produced nothing"
        ledger.text("gpu/nvidia-smi-q.txt", title_q, "gpu", gpu.data.get("raw_q"), reason=why)
    title_p = "driver version and per-GPU bus info from /proc"
    if not ctx.get("gpu_present"):
        ledger.add("gpu/proc-driver-nvidia.txt", title_p, "gpu", SKIPPED, reason="no NVIDIA GPU found")
        return
    text = ""
    for base in ([runner.host_path("/proc"), "/proc"] if runner.in_container else ["/proc"]):
        text = capture.read_glob(f"{base}/driver/nvidia/version")
        text += capture.read_glob(f"{base}/driver/nvidia/gpus/*/information")
        if text.strip():
            break
    ledger.text("gpu/proc-driver-nvidia.txt", title_p, "gpu", text,
                reason="/proc/driver/nvidia not present (driver not loaded?)")


def _ib_derived(ledger: Ledger, report: Report, ctx: Dict[str, Any]) -> None:
    ib = report.check("ib")
    title = "IB ports: state, rate, GUIDs, error and hw counters"
    if not ctx.get("ib_present") or ib is None or ib.status == Status.SKIPPED:
        ledger.add("ib/sysfs-ports.txt", title, "ib", SKIPPED, reason="no InfiniBand port found")
        return
    ports = ib.data.get("ports") or []
    lines: List[str] = []
    for p in ports:
        lines.append(f"== {p.get('name')}  pci {p.get('pci')}  port_guid {p.get('port_guid')}  "
                     f"node_guid {p.get('node_guid')}  fw {p.get('fw_ver')}  board {p.get('board_id')}")
        lines.append(f"   state {p.get('state')}/{p.get('phys_state')}  rate {p.get('rate')}  "
                     f"lid {p.get('lid')}  sm_lid {p.get('sm_lid')}")
        for k, v in sorted((p.get("counters") or {}).items()):
            lines.append(f"   counters/{k} = {v}")
        for k, v in sorted((p.get("hw_counters") or {}).items()):
            lines.append(f"   hw_counters/{k} = {v}")
    ledger.text("ib/sysfs-ports.txt", title, "ib", "\n".join(lines) + "\n" if lines else None,
                reason=ib.note or "no port data")
    for p in ports:
        nm = _safe(p.get("name", "port"))
        title_h = f"{p.get('name')}: optics, BER, link-down counter (host side)"
        if (p.get("mlxlink_raw") or "").strip():
            ledger.add(f"ib/mlxlink-host-{nm}.txt", title_h, "ib",
                       PARTIAL if p.get("mlxlink_error") else CAPTURED,
                       p["mlxlink_raw"].encode("utf-8", "replace"),
                       reason=p.get("mlxlink_error", ""), command=p.get("mlxlink_cmd", ""))
        else:
            ledger.add(f"ib/mlxlink-host-{nm}.txt", title_h, "ib", MISSING,
                       reason=p.get("mlxlink_error") or "not run (port has no PCI address)")
        peer = p.get("peer")
        title_p = f"{p.get('name')}: switch port at the far end (in-band)"
        if peer is None:
            if p.get("peer_skipped"):
                ledger.add(f"ib/peer-{nm}.txt", title_p, "ib", MISSING, reason=p["peer_skipped"])
            else:
                ledger.add(f"ib/peer-{nm}.txt", title_p, "ib", SKIPPED,
                           reason="port not ACTIVE" if p.get("state") != "ACTIVE" else "not requested")
            continue
        got = {k: v for k, v in (p.get("peer_raw") or {}).items() if v and v.strip()}
        for k, v in sorted(got.items()):
            ledger.add(f"ib/peer-{nm}-{_safe(k)}.txt", f"{title_p}: {k}", "ib", CAPTURED,
                       v.encode("utf-8", "replace"))
        errors = "; ".join(peer.get("errors") or [])
        if errors:
            ledger.add(f"ib/peer-{nm}-errors.txt", f"{title_p}: reads that failed", "ib",
                       PARTIAL if got else MISSING, (errors + "\n").encode() if got else None,
                       reason=errors)


def _pci_derived(ledger: Ledger, sysfs_root: str) -> None:
    title = "PCIe AER error counters (NVIDIA, Mellanox devices)"
    aer: List[str] = []
    seen = False
    for dev in sorted(glob.glob(os.path.join(sysfs_root, "bus/pci/devices/*"))):
        vendor = _read(os.path.join(dev, "vendor"))
        if vendor not in ("0x10de", "0x15b3"):
            continue
        seen = True
        parts = []
        for f in ("aer_dev_correctable", "aer_dev_nonfatal", "aer_dev_fatal"):
            v = _read(os.path.join(dev, f))
            if v is not None:
                parts.append(f"-- {f}\n{v}")
        if parts:
            aer.append(f"== {os.path.basename(dev)} vendor {vendor}\n" + "\n".join(parts))
    if aer:
        ledger.text("pci/aer-counters.txt", title, "pci", "\n".join(aer) + "\n")
    else:
        ledger.add("pci/aer-counters.txt", title, "pci", MISSING if seen else SKIPPED,
                   reason="kernel exposes no AER counters for these devices" if seen
                   else "no NVIDIA or Mellanox PCIe devices")


def _log_derived(ledger: Ledger, report: Report, full_kernel_log: bool, keep_process_names: bool) -> None:
    title = "kernel-log lines about GPUs, IB, PCIe, machine checks"
    klog = report.kernel_log
    if klog is None or klog.source == "none":
        ledger.add("logs/kernel.txt", title, "logs", MISSING,
                   reason=(klog.note if klog else "kernel log not read") + " (re-run with sudo)")
        return
    lines = klog.lines if full_kernel_log else logs.relevant_lines(klog)
    header = (f"# source: {klog.source} {klog.note}\n# since: {klog.since:%Y-%m-%dT%H:%M:%SZ}\n"
              f"# coverage: {klog.coverage()} - {klog.coverage_text()}\n"
              f"# {'all' if full_kernel_log else 'GPU/IB/PCIe/MCE-related'} lines: {len(lines)} "
              f"of {len(klog.lines)}\n")
    body = "\n".join(f"{ln.iso()} {ln.text}" for ln in lines)
    if not keep_process_names:
        body = logs.redact_process_names(body)
    late = klog.coverage() == "starts-late"
    reason = klog.coverage_text() if late else ("" if lines else "no relevant lines in the window")
    ledger.add("logs/kernel.txt", title, "logs", PARTIAL if late else CAPTURED,
               (header + body + "\n").encode("utf-8", "replace"), reason=reason)


def _bug_report(runner: Runner, ledger: Ledger) -> None:
    title = "nvidia-bug-report.sh output (--bug-report)"
    name = "diag/nvidia-bug-report.log.gz"
    if not runner.has("nvidia-bug-report.sh"):
        ledger.add(name, title, "diag", MISSING,
                   reason="nvidia-bug-report.sh not installed (the NVIDIA driver)")
        return
    with tempfile.TemporaryDirectory() as td:
        # In a container the script may run on the host through chroot: use the host's /tmp,
        # which we can read back through the host root.
        fname = f"provocative-nvbug-{os.getpid()}.log"
        seen_dir = runner.host_path("/tmp") if runner.in_container else td
        target = f"/tmp/{fname}" if runner.in_container else os.path.join(td, fname)
        res = runner.run(["nvidia-bug-report.sh", "--output-file", target], timeout=1800)
        produced = next((c for c in (os.path.join(seen_dir, fname + ".gz"), os.path.join(seen_dir, fname))
                         if os.path.exists(c)), None)
        if produced is None:
            ledger.add(name, title, "diag", MISSING, reason=res.describe_failure(),
                       command=" ".join(res.argv), rc=res.rc)
            return
        with open(produced, "rb") as fh:
            data = fh.read()
        if runner.in_container:
            with contextlib.suppress(OSError):
                os.remove(produced)
        out_name = "diag/" + os.path.basename(produced).replace(fname, "nvidia-bug-report.log")
        ledger.add(out_name, title, "diag", CAPTURED if res.ok else PARTIAL, data,
                   reason="" if res.ok else res.describe_failure(), command=" ".join(res.argv), rc=res.rc)


def build(
    runner: Runner,
    report: Report,
    out_path: Optional[str] = None,
    full_kernel_log: bool = False,
    dcgm_level: Optional[int] = None,
    bug_report: bool = False,
    keep_process_names: bool = False,
    fabric: bool = False,
    sysfs_root: str = "/sys",
) -> Tuple[str, str, Ledger]:
    """Collect everything, write the bundle, return (path, sha256, ledger).

    A failing item never stops the bundle; only failing to write the output file raises.
    """
    host = _safe(report.host.get("hostname") or "host") or "host"
    stamp = report.collected_at.replace(":", "").replace("-", "")
    prefix = f"provocative-bundle-{host}-{stamp}"
    out_path = os.path.abspath(out_path or f"{prefix}.tar.gz")
    if os.path.isdir(out_path):
        out_path = os.path.join(out_path, f"{prefix}.tar.gz")

    ctx = context(runner, report, sysfs_root, fabric=fabric, dcgm_level=dcgm_level)
    ledger = Ledger()
    for item in capture.build_plan(ctx):
        capture.run_item(runner, item, ctx, ledger)
    for name, fn in (("gpu", lambda: _gpu_derived(ledger, runner, report, ctx)),
                     ("ib", lambda: _ib_derived(ledger, report, ctx)),
                     ("pci", lambda: _pci_derived(ledger, sysfs_root)),
                     ("logs", lambda: _log_derived(ledger, report, full_kernel_log, keep_process_names))):
        try:
            fn()
        except Exception as exc:  # derived data is best effort too
            ledger.add(f"{name}/internal-error.txt", f"error while collecting {name} data", name, MISSING,
                       reason=f"internal error: {type(exc).__name__}: {exc}")
    if bug_report:
        _bug_report(runner, ledger)

    report.commands = [c.record() for c in runner.log]
    ledger.add("report.json", "full health report (findings, GPU and IB tables)", "report", CAPTURED,
               (json.dumps(strip_raw(report.to_dict()), indent=2, default=str) + "\n").encode())
    for f, t in (("capture.json", "this capture ledger, machine-readable"),
                 ("CAPTURE_REPORT.txt", "what was captured, what is missing and why"),
                 ("manifest.json", "commands run and sha256 of every file")):
        ledger.add(f, t, "report", CAPTURED, b"")
    ledger.files["capture.json"] = (json.dumps(
        {"schema": "provocative.capture/1", "counts": ledger.counts(),
         "entries": [e.to_dict() for e in ledger.entries]}, indent=2) + "\n").encode()
    ledger.files["CAPTURE_REPORT.txt"] = capture.render_report(ledger.entries).encode()
    manifest = {
        "schema": "provocative.bundle/2",
        "tool_version": __version__,
        "created_at": report.collected_at,
        "hostname": report.host.get("hostname"),
        "container": report.host.get("container"),
        "capture_counts": ledger.counts(),
        "commands": report.commands,
        "files": {n: {"bytes": len(d), "sha256": _sha256(d)} for n, d in sorted(ledger.files.items())},
    }
    ledger.files["manifest.json"] = (json.dumps(manifest, indent=2) + "\n").encode()
    for e in ledger.entries:  # the report files' sizes are only known now
        if e.file in ("capture.json", "CAPTURE_REPORT.txt", "manifest.json"):
            e.bytes = len(ledger.files[e.file])

    _write(out_path, prefix, ledger.files)
    with open(out_path, "rb") as fh:
        digest = _sha256(fh.read())
    return out_path, digest, ledger


def _write(path: str, prefix: str, files: Dict[str, bytes]) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh, tarfile.open(fileobj=fh, mode="w:gz") as tar:
        now = int(time.time())
        for name in sorted(files):
            data = files[name]
            info = tarfile.TarInfo(f"{prefix}/{name}")
            info.size = len(data)
            info.mtime = now
            info.mode = 0o600
            tar.addfile(info, io.BytesIO(data))
    # Written as root (sudo, or the container) into a user's directory: give the file to that
    # user so they can open and send it.
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        try:
            st = os.stat(os.path.dirname(path) or ".")
            if st.st_uid != 0:
                os.chown(path, st.st_uid, st.st_gid)
        except OSError:
            pass


def review(path: str) -> Tuple[str, Dict[str, Any]]:
    """Describe an existing bundle without extracting it: (text, capture ledger)."""
    with open(path, "rb") as fh:
        digest = _sha256(fh.read())
    size = os.path.getsize(path)
    cap: Dict[str, Any] = {}
    names: List[Tuple[str, int]] = []
    with tarfile.open(path, "r:gz") as tar:
        for m in tar.getmembers():
            if not m.isfile():
                continue
            rel = m.name.split("/", 1)[1] if "/" in m.name else m.name
            names.append((rel, m.size))
            if rel == "capture.json":
                f = tar.extractfile(m)
                cap = json.loads(f.read().decode()) if f else {}
    fields = capture.Entry.__dataclass_fields__
    if cap.get("entries"):
        entries = [capture.Entry(**{k: v for k, v in e.items() if k in fields}) for e in cap["entries"]]
        text = capture.render_report(entries, path, digest, size)
    else:  # bundles from 0.1.0 carry no ledger
        text = f"Capture report\n  bundle  {path}\n  sha256  {digest}\n  (no capture ledger in this bundle)\n"
    listing = "\n".join(f"    {n:<64} {s:>10}" for n, s in sorted(names))
    return text + "\n  Files in the bundle:\n" + listing + "\n", cap
