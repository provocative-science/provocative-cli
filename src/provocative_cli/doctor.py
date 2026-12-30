"""Run the checks once and assemble a Report."""

from __future__ import annotations

import datetime as dt
import traceback
from dataclasses import dataclass
from typing import Callable, List, Optional

from . import __version__, hostinfo, logs
from .cpu import health as cpu_health
from .gpu import health as gpu_health
from .gpu import nvlink, smi
from .ib import health as ib_health
from .model import CheckResult, Report, Status
from .runner import Runner


@dataclass
class Options:
    window: dt.timedelta = dt.timedelta(days=7)
    gpu: bool = True
    nvlink: Optional[bool] = None  # None: together with the gpu check
    nvlink_sample_s: Optional[float] = None
    nvlink_all: bool = False
    ib: bool = True
    cpu: bool = True
    cpu_probe: bool = True
    ib_selector: Optional[str] = None
    peer: bool = True
    mlxlink: bool = True
    keep_process_names: bool = False
    sysfs_root: str = "/sys"
    root: str = "/"


def _guarded(name: str, fn: Callable[[], CheckResult]) -> CheckResult:
    try:
        return fn()
    except Exception as exc:  # a broken check must not hide the others
        return CheckResult(name, Status.ERROR, note=f"{type(exc).__name__}: {exc}",
                           data={"traceback": traceback.format_exc()})


def _nvlink(runner: Runner, opts: Options, gpu: Optional[CheckResult]) -> CheckResult:
    gpus = None
    if gpu is not None:  # the gpu check ran: use its GPU list, and leave driver problems to it
        gpus = [smi.Gpu(**g) for g in gpu.data.get("gpus") or []]
        if not gpus:
            return CheckResult("nvlink", Status.SKIPPED, note="no GPU to check (see the gpu check)")
    return nvlink.check(runner, gpus, sample_s=opts.nvlink_sample_s, all_links=opts.nvlink_all)


def run(runner: Runner, opts: Options, now: Optional[dt.datetime] = None) -> Report:
    now = now or dt.datetime.now(dt.timezone.utc)
    report = Report(
        tool_version=__version__,
        collected_at=now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        host=hostinfo.collect(opts.root),
    )
    klog = logs.read_kernel_log(runner, opts.window, now=now)
    report.host["kernel_log"] = {
        "source": klog.source, "note": klog.note, "lines": len(klog.lines),
        "since": klog.since.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "journal_first": klog.journal_first.strftime("%Y-%m-%dT%H:%M:%SZ") if klog.journal_first else None,
        "coverage": klog.coverage(),
    }
    checks: List[CheckResult] = []
    up = report.host.get("uptime_s")
    boot_iso = (now - dt.timedelta(seconds=up)).strftime("%Y-%m-%dT%H:%M:%SZ") if up else None
    report.host["boot_time"] = boot_iso
    if opts.gpu:
        checks.append(_guarded("gpu", lambda: gpu_health.check(
            runner, klog, keep_process_names=opts.keep_process_names, boot_iso=boot_iso)))
    if opts.nvlink or (opts.nvlink is None and opts.gpu):
        gpu = checks[0] if opts.gpu else None
        checks.append(_guarded("nvlink", lambda: _nvlink(runner, opts, gpu)))
    if opts.ib:
        checks.append(_guarded("ib", lambda: ib_health.check(
            runner, klog, selector=opts.ib_selector, with_peer=opts.peer,
            with_mlxlink=opts.mlxlink, sysfs_root=opts.sysfs_root)))
    if opts.cpu:
        checks.append(_guarded("cpu", lambda: cpu_health.check(sysfs_root=opts.sysfs_root,
                                                               probe_load=opts.cpu_probe)))
    report.checks = checks
    report.commands = [c.record() for c in runner.log]
    report.kernel_log = klog
    return report
