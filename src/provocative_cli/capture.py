"""The capture plan and ledger behind `provocative bundle`.

Every piece of data the bundle can hold is an :class:`Item` in :data:`PLAN`: what it is, why
support needs it, the command that produces it and what to install if that command is missing.
Collection never stops on a failure: each item ends up in the ledger as

* ``captured`` — full output;
* ``partial``  — some output, but the command failed or timed out (kept, marked);
* ``missing``  — no data: tool not installed, permission denied, or the command failed;
* ``skipped``  — not applicable on this host (no GPUs, no InfiniBand) or not requested.

The ledger is printed before the user sends the bundle and is stored inside it
(``CAPTURE_REPORT.txt`` and ``capture.json``).
"""

from __future__ import annotations

import glob
import os
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .runner import CmdResult, Runner

CAPTURED, PARTIAL, MISSING, SKIPPED = "captured", "partial", "missing", "skipped"
ORDER = {MISSING: 0, PARTIAL: 1, CAPTURED: 2, SKIPPED: 3}

PKG = {
    "nvidia-smi": "the NVIDIA driver",
    "dcgmi": "NVIDIA DCGM (datacenter-gpu-manager)",
    "nvidia-bug-report.sh": "the NVIDIA driver",
    "smpquery": "infiniband-diags",
    "perfquery": "infiniband-diags",
    "ibstat": "infiniband-diags",
    "ibstatus": "infiniband-diags",
    "sminfo": "infiniband-diags",
    "iblinkinfo": "infiniband-diags",
    "ibv_devinfo": "ibverbs-utils / rdma-core",
    "ibdev2netdev": "MLNX_OFED / DOCA-OFED",
    "ofed_info": "MLNX_OFED / DOCA-OFED",
    "mlxlink": "NVIDIA MFT (or mstlink from mstflint)",
    "rdma": "iproute2",
    "lspci": "pciutils",
    "dmidecode": "dmidecode",
    "ipmitool": "ipmitool",
    "journalctl": "systemd",
    "systemctl": "systemd",
    "dpkg-query": "dpkg",
    "rpm": "rpm",
}


@dataclass
class Item:
    file: str  # path inside the bundle
    title: str  # what it is, for the user
    category: str  # system | cpu | gpu | ib | pci | logs | diag | report
    argvs: Sequence[Sequence[str]] = ()  # alternatives, first that runs wins
    applies: str = "always"  # always | gpu | ib | flag
    root: bool = False  # needs root for full data
    host_tool: bool = False  # in a container, must be the host's binary (packages, services)
    timeout: int = 60
    ok_rcs: Tuple[int, ...] = (0,)
    skip_rcs: Tuple[int, ...] = ()  # exit codes meaning "not applicable here" (e.g. no such unit)
    skip_note: str = ""
    empty_note: str = ""  # a successful run with no output means "not applicable": say why
    unit: str = ""  # systemd unit this item is about: skipped when the host has no such unit
    needs_umad: bool = False  # InfiniBand management datagrams (ib_umad kernel module)
    transform: Optional[Callable[[str], str]] = None
    describe: str = ""  # shown in --plan when there is no command (derived items)

    def command_text(self, width: int = 0) -> str:
        if self.argvs:
            text = " ".join(self.argvs[0])
            if width and len(text) > width:
                text = text[: width - 3] + "..."
            return text + (f"  (or {len(self.argvs) - 1} fallback)" if len(self.argvs) > 1 else "")
        return self.describe


@dataclass
class Entry:
    file: str
    title: str
    category: str
    status: str
    reason: str = ""
    bytes: int = 0
    command: str = ""
    rc: Optional[int] = None
    duration_s: float = 0.0
    via_host: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return dict(self.__dict__)


@dataclass
class Ledger:
    entries: List[Entry] = field(default_factory=list)
    files: Dict[str, bytes] = field(default_factory=dict)

    def add(self, file: str, title: str, category: str, status: str, data: Optional[bytes] = None,
            reason: str = "", **kw: Any) -> Entry:
        if data is not None and status in (CAPTURED, PARTIAL):
            self.files[file] = data
        e = Entry(file=file, title=title, category=category, status=status, reason=reason,
                  bytes=len(data) if data is not None and status in (CAPTURED, PARTIAL) else 0, **kw)
        self.entries.append(e)
        return e

    def text(self, file: str, title: str, category: str, text: Optional[str], reason: str = "",
             status: Optional[str] = None) -> Entry:
        if text is None or not text.strip():
            return self.add(file, title, category, status or MISSING, reason=reason or "no data")
        return self.add(file, title, category, status or CAPTURED, text.encode("utf-8", "replace"),
                        reason=reason)

    def counts(self) -> Dict[str, int]:
        c = {CAPTURED: 0, PARTIAL: 0, MISSING: 0, SKIPPED: 0}
        for e in self.entries:
            c[e.status] = c.get(e.status, 0) + 1
        return c


# --- small helpers used by transforms --------------------------------------------------------

_PKG_RE = re.compile(
    r"nvidia|cuda|libnvidia|fabricmanager|dcgm|datacenter-gpu|mlnx|ofed|doca|rdma|ibverbs|"
    r"infiniband|ibacm|libmlx|mft|mstflint|ucx|nccl|linux-image|linux-modules|kernel", re.I)


def filter_packages(text: str) -> str:
    keep = [ln for ln in text.splitlines() if _PKG_RE.search(ln)]
    return "\n".join(keep) + ("\n" if keep else "")


_IRQ_RE = re.compile(r"^\s*(CPU\d|THR|TRM|MCE|MCP|DFR|HYP):?")


def filter_interrupts(text: str) -> str:
    """/proc/interrupts: keep the CPU header and the thermal / machine-check rows only."""
    keep = [ln for ln in text.splitlines() if _IRQ_RE.match(ln)]
    return "\n".join(keep) + ("\n" if keep else "")


# --- the plan --------------------------------------------------------------------------------


def _since_arg(ctx: Dict[str, Any]) -> str:
    return str(ctx.get("since_local", "7 days ago"))


def build_plan(ctx: Dict[str, Any]) -> List[Item]:
    """The static part of the plan (commands); derived items are added by bundle.py."""
    since = _since_arg(ctx)
    plan = [
        Item("system/uname.txt", "kernel version", "system", [["uname", "-a"]]),
        Item("system/uptime.txt", "uptime and load", "system", [["uptime"]]),
        Item("system/journal-boots.txt", "boots the journal still holds, with first and last entry (UTC)",
             "system", [["journalctl", "--utc", "--list-boots", "--no-pager"]], root=True, host_tool=True),
        Item("system/dmidecode.txt", "system, board, chassis and BIOS identity (serial numbers)", "system",
             [["dmidecode", "-t", "system", "-t", "baseboard", "-t", "chassis", "-t", "bios"]], root=True),
        Item("system/packages.txt", "versions of NVIDIA, CUDA, OFED/DOCA, RDMA and kernel packages",
             "system", [["dpkg-query", "-W", "-f", "${Package} ${Version}\\n"], ["rpm", "-qa"]],
             host_tool=True, transform=filter_packages),
        # `sel list`, not `sel elist`: elist resolves every sensor name over the slow in-band
        # interface (45 s+ on some boards); support decodes the raw list.
        Item("system/ipmi-sel.txt", "BMC hardware event log, read in-band", "system",
             [["ipmitool", "sel", "list"]], root=True, timeout=30),
        Item("cpu/lscpu.txt", "CPU model, sockets, cores, NUMA layout, frequency range", "cpu", [["lscpu"]]),
        Item("cpu/dmidecode-processor.txt", "CPU sockets as the BIOS reports them (speeds, status)", "cpu",
             [["dmidecode", "-t", "processor"]], root=True),
        Item("cpu/interrupts-thermal-mce.txt", "thermal and machine-check interrupt counters per CPU", "cpu",
             [["cat", "/proc/interrupts"]], transform=filter_interrupts),
        Item("pci/lspci-tree.txt", "PCIe topology", "pci", [["lspci", "-tv"]]),
        Item("pci/lspci-nvidia.txt", "NVIDIA PCIe devices: link speed/width, AER status", "pci",
             [["lspci", "-vvv", "-d", "10de:"]], root=True, empty_note="no NVIDIA PCIe devices"),
        Item("pci/lspci-mellanox.txt", "Mellanox/NVIDIA network devices: link speed/width, AER", "pci",
             [["lspci", "-vvv", "-d", "15b3:"]], root=True, empty_note="no Mellanox/NVIDIA network devices"),
        Item("gpu/nvidia-smi-query.csv", "per-GPU identity, ECC counters, PCIe link, clocks, power",
             "gpu", [["nvidia-smi", "--query-gpu=index,pci.bus_id,name,serial,uuid,vbios_version,"
                      "temperature.gpu,power.draw,power.limit,clocks.sm,clocks.max.sm,"
                      "pcie.link.gen.current,pcie.link.gen.max,pcie.link.width.current,"
                      "pcie.link.width.max,ecc.mode.current,ecc.errors.corrected.aggregate.total,"
                      "ecc.errors.uncorrected.aggregate.total", "--format=csv"]], applies="gpu"),
        Item("gpu/nvidia-smi-remapped-rows.csv", "HBM row remapping per GPU", "gpu",
             [["nvidia-smi", "--query-remapped-rows=gpu_bus_id,gpu_uuid,remapped_rows.correctable,"
               "remapped_rows.uncorrectable,remapped_rows.pending,remapped_rows.failure", "--format=csv"]],
             applies="gpu", skip_note="not supported on this GPU model"),
        Item("gpu/nvidia-smi-topo.txt", "GPU / NIC / CPU affinity matrix", "gpu",
             [["nvidia-smi", "topo", "-m"]], applies="gpu"),
        Item("gpu/nvidia-smi-nvlink-status.txt", "NVLink state per GPU", "gpu",
             [["nvidia-smi", "nvlink", "--status"]], applies="gpu"),
        Item("gpu/nvidia-smi-nvlink-errors.txt", "NVLink error counters", "gpu",
             [["nvidia-smi", "nvlink", "--errorcounters"]], applies="gpu"),
        Item("gpu/fabricmanager-status.txt", "NVIDIA Fabric Manager service (NVSwitch systems)", "gpu",
             [["systemctl", "status", "nvidia-fabricmanager", "--no-pager", "-l"]], applies="gpu",
             host_tool=True, ok_rcs=(0, 3), skip_rcs=(4,), unit="nvidia-fabricmanager",
             skip_note="service not installed (normal on GPUs without NVSwitch)"),
        Item("gpu/fabricmanager-journal.txt", "Fabric Manager log for the window", "gpu",
             [["journalctl", "-u", "nvidia-fabricmanager", "--no-pager", "-q", "-o", "short-iso-precise",
               "--since", since]], applies="gpu", host_tool=True, root=True, unit="nvidia-fabricmanager",
             skip_note="service not installed (normal on GPUs without NVSwitch)",
             empty_note="no Fabric Manager log entries in the window"),
        Item("gpu/persistenced-status.txt", "nvidia-persistenced service", "gpu",
             [["systemctl", "status", "nvidia-persistenced", "--no-pager", "-l"]], applies="gpu",
             host_tool=True, ok_rcs=(0, 3), skip_rcs=(4,), unit="nvidia-persistenced",
             skip_note="service not installed"),
        Item("gpu/dcgmi-discovery.txt", "GPUs as DCGM sees them", "gpu", [["dcgmi", "discovery", "-l"]],
             applies="gpu", skip_note="DCGM host engine not running"),
        Item("ib/ibstat.txt", "InfiniBand adapters, ports, firmware, GUIDs", "ib", [["ibstat"]],
             applies="ib"),
        Item("ib/ibv_devinfo.txt", "RDMA device capabilities", "ib", [["ibv_devinfo", "-v"]], applies="ib"),
        Item("ib/ibdev2netdev.txt", "IB device to network interface map", "ib", [["ibdev2netdev", "-v"]],
             applies="ib", host_tool=True),
        Item("ib/ofed_info.txt", "OFED/DOCA driver version", "ib", [["ofed_info", "-s"]], applies="ib",
             host_tool=True),
        Item("ib/rdma-link.txt", "RDMA link state", "ib", [["rdma", "link", "show"]], applies="ib"),
        Item("ib/sminfo.txt", "subnet manager seen from this host", "ib", [["sminfo"]], applies="ib",
             root=True, needs_umad=True),
    ]
    if ctx.get("fabric"):
        plan.append(Item("ib/iblinkinfo.txt", "every link in the InfiniBand fabric (--fabric)", "ib",
                         [["iblinkinfo", "--switches-only", "-l"]], applies="ib", root=True, timeout=180,
                         needs_umad=True))
    if ctx.get("dcgm_level"):
        lvl = str(ctx["dcgm_level"])
        plan.append(Item(f"diag/dcgmi-diag-r{lvl}.txt", f"DCGM diagnostic level {lvl} (--dcgm-level)",
                         "diag", [["dcgmi", "diag", "-r", lvl]], applies="gpu", timeout=7200))
    return plan


DERIVED_DESCRIPTIONS = [
    ("report.json", "everything `provocative doctor --json` reports (findings, GPU and port tables)"),
    ("gpu/nvidia-smi-q.txt", "full `nvidia-smi -q`, with process names removed"),
    ("gpu/proc-driver-nvidia.txt", "driver version and per-GPU bus information from /proc"),
    ("ib/sysfs-ports.txt", "every IB port: state, rate, GUIDs, all error and hw counters"),
    ("ib/mlxlink-host-<port>.txt", "per IB port: optics, BER, link-down counter (mlxlink/mstlink)"),
    ("ib/peer-<port>-*.txt", "per IB port: the switch port at the far end, read in-band"),
    ("pci/aer-counters.txt", "PCIe AER error counters of NVIDIA and Mellanox devices"),
    ("logs/kernel.txt", "kernel-log lines about GPUs, InfiniBand, PCIe and machine checks"),
    ("CAPTURE_REPORT.txt", "this report: what was captured, what is missing and why"),
    ("manifest.json", "every command run (exit code, time) and the sha256 of every file"),
]


def run_item(runner: Runner, item: Item, ctx: Dict[str, Any], ledger: Ledger) -> Entry:
    """Run one planned item and record the outcome. Never raises."""
    try:
        if item.applies == "gpu" and not ctx.get("gpu_present"):
            return ledger.add(item.file, item.title, item.category, SKIPPED, reason="no NVIDIA GPU found")
        if item.applies == "ib" and not ctx.get("ib_present"):
            return ledger.add(item.file, item.title, item.category, SKIPPED,
                              reason="no InfiniBand port found")
        if item.needs_umad and not ctx.get("umad", True):
            return ledger.add(item.file, item.title, item.category, MISSING,
                              reason="ib_umad kernel module not loaded (no /sys/class/infiniband_mad/umad*)")
        if item.unit and not unit_installed(runner, item.unit):
            return ledger.add(item.file, item.title, item.category, SKIPPED,
                              reason=item.skip_note or f"{item.unit} not installed")
        tried: List[str] = []
        last: Optional[CmdResult] = None
        for argv in item.argvs:
            tool = argv[0]
            if item.host_tool and runner.in_container:
                found = runner.resolve_host(tool)  # type: ignore[attr-defined]
            else:
                found = runner.resolve(tool)
            if found is None:
                tried.append(f"{tool} not installed ({PKG.get(tool, 'package unknown')})")
                continue
            res = runner.run(list(argv), timeout=item.timeout, host_only=item.host_tool)
            last = res
            out = res.stdout
            if res.stderr.strip() and not res.ok:
                out += f"\n--- stderr ---\n{res.stderr}"
            if item.transform is not None and res.stdout.strip():
                out = item.transform(res.stdout)
            common = {"command": " ".join(res.argv), "rc": res.rc,
                      "duration_s": round(res.duration_s, 2), "via_host": res.via_host}
            if item.empty_note and res.rc in item.ok_rcs and not res.timed_out and not res.stdout.strip():
                return ledger.add(item.file, item.title, item.category, SKIPPED, reason=item.empty_note,
                                  **common)
            if res.rc in item.skip_rcs:
                return ledger.add(item.file, item.title, item.category, SKIPPED,
                                  reason=item.skip_note or f"not applicable (exit {res.rc})", **common)
            if res.rc in item.ok_rcs and not res.timed_out and res.stdout.strip():
                return ledger.add(item.file, item.title, item.category, CAPTURED,
                                  out.encode("utf-8", "replace"), **common)
            if res.stdout.strip():
                why = (f"timed out after {res.duration_s:.0f}s" if res.timed_out
                       else f"exit {res.rc}: {_tail(res)}")
                return ledger.add(item.file, item.title, item.category, PARTIAL,
                                  out.encode("utf-8", "replace"), reason=why, **common)
            tried.append(_failure_reason(res, item, runner))
        reason = "; ".join(tried) or "no command"
        if last is not None:
            return ledger.add(item.file, item.title, item.category, MISSING, reason=reason,
                              command=" ".join(last.argv), rc=last.rc,
                              duration_s=round(last.duration_s, 2), via_host=last.via_host)
        return ledger.add(item.file, item.title, item.category, MISSING, reason=reason)
    except Exception as exc:  # one broken item must not lose the rest of the bundle
        return ledger.add(item.file, item.title, item.category, MISSING,
                          reason=f"internal error: {type(exc).__name__}: {exc}")


UNIT_DIRS = ("/etc/systemd/system", "/run/systemd/system", "/lib/systemd/system", "/usr/lib/systemd/system")


def unit_installed(runner: Runner, unit: str) -> bool:
    name = unit if "." in unit else unit + ".service"
    return any(os.path.exists(runner.host_path(f"{d}/{name}")) for d in UNIT_DIRS)


def _tail(res: CmdResult) -> str:
    lines = (res.stderr or res.stdout).strip().splitlines()
    return lines[-1][:200] if lines else "no output"


def _failure_reason(res: CmdResult, item: Item, runner: Runner) -> str:
    if res.missing:
        return f"{res.argv[0]} not installed ({PKG.get(res.argv[0], 'package unknown')})"
    if res.timed_out:
        return f"{res.argv[0]} timed out after {res.duration_s:.0f}s with no output"
    tail = _tail(res)
    no_systemd = r"Failed to connect to bus|Running in chroot|System has not been booted"
    if item.unit and re.search(no_systemd, tail):
        return ("the service is installed, but its state cannot be read from here (systemctl cannot "
                "reach the host's systemd, e.g. inside the container); run outside the container for it")
    if item.root and not _is_root() and re.search(r"permission|denied|not permitted|root", tail, re.I):
        return f"needs root: {tail}"
    if res.rc in item.ok_rcs and not (res.stdout or "").strip():
        return f"{res.argv[0]} ran but printed nothing (nothing of this kind found on the host)"
    if item.skip_note and res.rc not in (None,):
        return f"{item.skip_note} ({res.argv[0]} exit {res.rc}: {tail})"
    return f"{res.argv[0]} exit {res.rc}: {tail}"


def _is_root() -> bool:
    return hasattr(os, "geteuid") and os.geteuid() == 0


def read_glob(pattern: str) -> str:
    out = []
    for p in sorted(glob.glob(pattern)):
        try:
            with open(p, encoding="utf-8", errors="replace") as fh:
                out.append(f"== {p}\n{fh.read().rstrip()}\n")
        except OSError as exc:
            out.append(f"== {p}\n(unreadable: {exc})\n")
    return "\n".join(out)


# --- rendering ---------------------------------------------------------------------------------


def render_plan(items: List[Item], ctx: Dict[str, Any], runner: Runner) -> str:
    lines = ["What `provocative bundle` will capture on this host", ""]
    lines.append(f"  GPUs found: {'yes' if ctx.get('gpu_present') else 'no'}    "
                 f"InfiniBand ports: {ctx.get('ib_ports', 0)}    running as root: "
                 f"{'yes' if _is_root() else 'no (some items will be limited)'}"
                 + (f"    container, host at {runner.host_root}" if runner.in_container else ""))
    lines.append("")
    rows = []
    for it in items:
        if it.applies == "gpu" and not ctx.get("gpu_present"):
            avail = "skip: no GPU"
        elif it.applies == "ib" and not ctx.get("ib_present"):
            avail = "skip: no IB"
        else:
            tools = [a[0] for a in it.argvs]
            if not tools:
                avail = "yes"
            elif any((runner.resolve_host(t) if it.host_tool and runner.in_container  # type: ignore[attr-defined]
                      else runner.resolve(t)) for t in tools):
                avail = "yes" if (not it.root or _is_root()) else "yes (needs root)"
            else:
                avail = "MISSING: " + PKG.get(tools[0], tools[0])
        rows.append((it.file, avail, it.title, it.command_text(width=100)))
    w0 = max(len(r[0]) for r in rows)
    w1 = max(len(r[1]) for r in rows)
    lines.append(f"  {'FILE':<{w0}}  {'AVAILABLE':<{w1}}  WHAT (COMMAND)")
    for f, a, t, c in rows:
        lines.append(f"  {f:<{w0}}  {a:<{w1}}  {t}")
        lines.append(f"  {'':<{w0}}  {'':<{w1}}    $ {c}")
    lines.append("")
    lines.append("  Always included (built from the checks):")
    for f, d in DERIVED_DESCRIPTIONS:
        lines.append(f"    {f:<30} {d}")
    lines.append("")
    lines.append("  Never included: process names (unless --keep-process-names), environment variables,")
    lines.append("  user files, shell history, network configuration, unrelated kernel-log lines.")
    return "\n".join(lines) + "\n"


def render_report(entries: List[Entry], bundle_path: Optional[str] = None, sha256: Optional[str] = None,
                  size: Optional[int] = None) -> str:
    c = {CAPTURED: 0, PARTIAL: 0, MISSING: 0, SKIPPED: 0}
    for e in entries:
        c[e.status] = c.get(e.status, 0) + 1
    lines = ["Capture report"]
    if bundle_path:
        lines.append(f"  bundle  {bundle_path}" + (f"  ({_human(size)})" if size else ""))
    if sha256:
        lines.append(f"  sha256  {sha256}")
    lines.append(f"  {c[CAPTURED]} captured, {c[PARTIAL]} partial, {c[MISSING]} missing, "
                 f"{c[SKIPPED]} not applicable")
    lines.append("")
    w = max((len(e.file) for e in entries), default=10)
    for e in sorted(entries, key=lambda e: (ORDER.get(e.status, 9), e.category, e.file)):
        size_s = _human(e.bytes) if e.bytes else ""
        lines.append(f"  {e.status.upper():<8}  {e.file:<{w}}  {size_s:>8}  {e.title}")
        if e.reason and e.status != CAPTURED:
            lines.append(f"  {'':<8}  {'':<{w}}  {'':>8}  -> {e.reason}")
    if c[MISSING]:
        lines.append("")
        lines.append("  Missing items do not stop support from starting; the reasons above say what")
        lines.append("  to install or whether to re-run with sudo if you want them included.")
    return "\n".join(lines) + "\n"


def _human(n: Optional[int]) -> str:
    if not n:
        return "0 B"
    f = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if f < 1024 or unit == "GB":
            return f"{f:.0f} {unit}" if unit == "B" else f"{f:.1f} {unit}"
        f /= 1024
    return f"{n} B"
