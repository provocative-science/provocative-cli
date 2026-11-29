"""CPU clock check: is any socket held below the clock the OS asked for, and why (read-only).

Per socket (physical package) it reads:

* the OS frequency policy of its CPUs (cpufreq driver, governor, min/max, BIOS ``_PPC`` limit);
* the MEASURED clock of one busy CPU: a short busy loop is pinned to one CPU of each socket for
  about a second, while that CPU's ``scaling_cur_freq`` is read (on x86 a busy CPU reports the
  APERF/MPERF-measured clock; an idle one may report the P-state the OS last requested);
* the package temperature (k10temp ``Tctl`` on AMD, coretemp ``Package id N`` on Intel);
* on AMD with the ``amd_hsmp`` driver loaded: the CPU's own report of the frequency limit in
  force and its source (PROCHOT, VRHOT, PPT/TDC, an APML or HSMP agent, ...), PROCHOT status,
  socket power and power limit, Fmax/Fmin (see :mod:`hsmp`).

Nothing is written. The busy loop is the only load it adds (one CPU per socket, ~1 s); turn it
off with ``probe=False`` (``--no-probe``).

Written for a real case (2026-11): on a dual AMD EPYC 9555 host, socket 0 ran at ~610 MHz under
load while socket 1 ran at 4.4 GHz; the OS policy was identical on both, so the limit came from
the hardware or firmware, and only HSMP names which one.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional

from ..model import CheckResult, Finding, Severity, Status
from . import hsmp as hsmp_mod

COMPONENT = "cpu"
# HSMP limit sources that mean something is wrong (not "the SKU's max" or ordinary power limits).
BAD_SOURCES = {
    "PROCHOT": Severity.CRIT,
    "VRHOT(Voltage Regulator Hot)": Severity.CRIT,
    "cHTC-Active": Severity.WARN,
    "Reliability Limit": Severity.WARN,
    "APML Agent": Severity.WARN,
    "HSMP Agent": Severity.WARN,
}


def _read(path: Path) -> Optional[str]:
    try:
        return path.read_text().strip()
    except OSError:
        return None


def _int(path: Path) -> Optional[int]:
    text = _read(path)
    try:
        return int(text) if text is not None else None
    except ValueError:
        return None


def parse_cpulist(text: str) -> List[int]:
    out: List[int] = []
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            out.extend(range(int(a), int(b) + 1))
        else:
            out.append(int(part))
    return out


def cpulist(cpus: List[int]) -> str:
    out: List[str] = []
    s = sorted(cpus)
    i = 0
    while i < len(s):
        j = i
        while j + 1 < len(s) and s[j + 1] == s[j] + 1:
            j += 1
        out.append(str(s[i]) if i == j else f"{s[i]}-{s[j]}")
        i = j + 1
    return ",".join(out)


@dataclass
class Socket:
    package: int
    cpus: List[int] = field(default_factory=list)
    driver: str = ""
    governors: List[str] = field(default_factory=list)
    min_khz: Optional[int] = None  # lowest scaling_min_freq
    max_khz: Optional[int] = None  # highest scaling_max_freq
    hw_min_khz: Optional[int] = None  # cpuinfo_min_freq
    hw_max_khz: Optional[int] = None  # cpuinfo_max_freq
    bios_limit_khz: Optional[int] = None
    requested_khz: List[int] = field(default_factory=list)  # scaling_available_frequencies
    probe_cpu: Optional[int] = None
    probe_mhz: Optional[int] = None
    probe_note: str = ""
    busy_max_mhz: Optional[int] = None  # highest measured value seen on any of its CPUs
    temp_c: Optional[float] = None
    temp_label: str = ""

    def to_dict(self) -> Dict[str, object]:
        return {
            "package": self.package,
            "cpus": cpulist(self.cpus),
            "cpu_count": len(self.cpus),
            "cpufreq_driver": self.driver,
            "governors": self.governors,
            "scaling_min_mhz": _mhz(self.min_khz),
            "scaling_max_mhz": _mhz(self.max_khz),
            "hw_min_mhz": _mhz(self.hw_min_khz),
            "hw_max_mhz": _mhz(self.hw_max_khz),
            "bios_limit_mhz": _mhz(self.bios_limit_khz),
            "probe_cpu": self.probe_cpu,
            "probe_mhz": self.probe_mhz,
            "probe_note": self.probe_note,
            "busy_max_mhz": self.busy_max_mhz,
            "temp_c": self.temp_c,
            "temp_label": self.temp_label,
        }


def _mhz(khz: Optional[int]) -> Optional[int]:
    return round(khz / 1000) if khz is not None else None


def discover(sysfs_root: str = "/sys") -> Dict[int, Socket]:
    base = Path(sysfs_root) / "devices" / "system" / "cpu"
    online = _read(base / "online")
    cpus = (
        parse_cpulist(online)
        if online
        else sorted(int(p.name[3:]) for p in base.glob("cpu[0-9]*") if p.name[3:].isdigit())
    )
    sockets: Dict[int, Socket] = {}
    for cpu in cpus:
        d = base / f"cpu{cpu}"
        pkg = _int(d / "topology" / "physical_package_id")
        sock = sockets.setdefault(pkg if pkg is not None else 0, Socket(pkg if pkg is not None else 0))
        sock.cpus.append(cpu)
        f = d / "cpufreq"
        if not f.is_dir():
            continue
        sock.driver = sock.driver or (_read(f / "scaling_driver") or "")
        gov = _read(f / "scaling_governor")
        if gov and gov not in sock.governors:
            sock.governors.append(gov)
        for attr, pick in (
            ("min_khz", min),
            ("max_khz", max),
            ("hw_min_khz", min),
            ("hw_max_khz", max),
            ("bios_limit_khz", min),
        ):
            name = {
                "min_khz": "scaling_min_freq",
                "max_khz": "scaling_max_freq",
                "hw_min_khz": "cpuinfo_min_freq",
                "hw_max_khz": "cpuinfo_max_freq",
                "bios_limit_khz": "bios_limit",
            }[attr]
            v = _int(f / name)
            if v is not None:
                cur = getattr(sock, attr)
                setattr(sock, attr, v if cur is None else pick(cur, v))
        avail = _read(f / "scaling_available_frequencies")
        if avail and not sock.requested_khz:
            sock.requested_khz = sorted(int(x) for x in avail.split() if x.isdigit())
    return dict(sorted(sockets.items()))


def _measured(khz: Optional[int], sock: Socket) -> bool:
    """A value the kernel measured, not a P-state the OS requested (acpi-cpufreq reports those)."""
    if khz is None or khz <= 0:
        return False
    if sock.requested_khz:
        return khz not in sock.requested_khz
    return khz % 100000 != 0


def sample_all(sockets: Dict[int, Socket], sysfs_root: str) -> None:
    base = Path(sysfs_root) / "devices" / "system" / "cpu"
    for sock in sockets.values():
        for cpu in sock.cpus:
            khz = _int(base / f"cpu{cpu}" / "cpufreq" / "scaling_cur_freq")
            if _measured(khz, sock):
                mhz = round(khz / 1000)  # type: ignore[operator]
                sock.busy_max_mhz = max(sock.busy_max_mhz or 0, mhz)


Spinner = Callable[[List[int], float], Callable[[], None]]  # (cpus, seconds) -> stop()


def spin(cpus: List[int], seconds: float) -> Callable[[], None]:
    """Start one busy loop per CPU (pinned there); returns a function that stops them."""
    code = (
        "import os,sys,time\nos.sched_setaffinity(0,{int(sys.argv[1])})\n"
        "e=time.time()+float(sys.argv[2])\nwhile time.time()<e: pass\n"
    )
    procs = []
    for cpu in cpus:
        procs.append(
            subprocess.Popen(
                [sys.executable, "-c", code, str(cpu), str(seconds)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        )

    def stop() -> None:
        for p in procs:
            try:
                p.wait(timeout=seconds + 5)
            except subprocess.TimeoutExpired:
                p.kill()

    return stop


def probe(
    sockets: Dict[int, Socket],
    sysfs_root: str,
    spinner: Spinner = spin,
    sleep: Callable[[float], None] = time.sleep,
    seconds: float = 1.0,
) -> None:
    """Measure one busy CPU per socket: pinned busy loops, then scaling_cur_freq while they run."""
    try:
        allowed = os.sched_getaffinity(0)
    except (AttributeError, OSError):
        allowed = set()
    picks: Dict[int, int] = {}
    for pkg, sock in sockets.items():
        usable = [c for c in sock.cpus if not allowed or c in allowed]
        if not usable:
            sock.probe_note = "no CPU of this socket is usable here (affinity / container cpuset)"
            continue
        picks[pkg] = usable[-1]  # the last CPU: least likely to be the one interrupts and pinned jobs use
    if not picks:
        return
    stop = spinner(list(picks.values()), seconds)
    try:
        sleep(seconds * 0.3)
        base = Path(sysfs_root) / "devices" / "system" / "cpu"
        best: Dict[int, int] = {}
        for _ in range(5):
            for pkg, cpu in picks.items():
                khz = _int(base / f"cpu{cpu}" / "cpufreq" / "scaling_cur_freq")
                if _measured(khz, sockets[pkg]):
                    best[pkg] = max(best.get(pkg, 0), round(khz / 1000))  # type: ignore[operator]
            sleep(seconds * 0.1)
    finally:
        stop()
    for pkg, cpu in picks.items():
        sockets[pkg].probe_cpu = cpu
        if pkg in best:
            sockets[pkg].probe_mhz = best[pkg]
        else:
            sockets[pkg].probe_note = (
                "scaling_cur_freq gave no measured value while CPU "
                f"{cpu} was busy (this kernel/driver reports the requested clock)"
            )


def temperatures(sockets: Dict[int, Socket], sysfs_root: str) -> None:
    """k10temp Tctl per socket (ordered by the DF device's PCI address), or coretemp's package sensor."""
    k10: List[tuple] = []
    for hw in sorted((Path(sysfs_root) / "class" / "hwmon").glob("hwmon*")):
        name = _read(hw / "name")
        if name == "k10temp":
            dev = os.path.realpath(hw / "device")
            t = _int(hw / "temp1_input")
            if t is not None:
                k10.append((os.path.basename(dev), t / 1000))
        elif name == "coretemp":
            for label_file in hw.glob("temp*_label"):
                label = _read(label_file) or ""
                if label.startswith("Package id "):
                    pkg = int(label.split()[-1]) if label.split()[-1].isdigit() else None
                    t = _int(label_file.with_name(label_file.name.replace("_label", "_input")))
                    if pkg in sockets and t is not None:
                        sockets[pkg].temp_c, sockets[pkg].temp_label = t / 1000, label
    for (dev, t), pkg in zip(sorted(k10), sorted(sockets)):
        sockets[pkg].temp_c, sockets[pkg].temp_label = t, f"Tctl ({dev})"


def apic_ids(cpus: Dict[int, int], proc_root: str = "/proc") -> Dict[int, int]:
    """socket -> APIC id of the given CPU, from /proc/cpuinfo."""
    out: Dict[int, int] = {}
    wanted = {cpu: pkg for pkg, cpu in cpus.items()}
    current = None
    try:
        text = Path(proc_root, "cpuinfo").read_text()
    except OSError:
        return out
    for line in text.splitlines():
        key, _, value = line.partition(":")
        key, value = key.strip(), value.strip()
        if key == "processor" and value.isdigit():
            current = int(value)
        elif key == "apicid" and current in wanted and value.isdigit():
            out[wanted[current]] = int(value)
    return out


PROC_ROOT = "/proc"


def kernel_release() -> str:
    """The running kernel (a container shares the host's)."""
    return os.uname().release


def cpu_family_model(proc_root: str) -> tuple:
    """(family, model) of the first CPU in /proc/cpuinfo, or (None, None)."""
    family = model = None
    try:
        text = Path(proc_root, "cpuinfo").read_text()
    except OSError:
        return None, None
    for line in text.splitlines():
        key, _, value = line.partition(":")
        key, value = key.strip(), value.strip()
        if key == "cpu family" and value.isdigit() and family is None:
            family = int(value)
        elif key == "model" and value.isdigit() and model is None:
            model = int(value)
        if not line.strip() and family is not None:
            break
    return family, model


def check(
    sysfs_root: str = "/sys",
    proc_root: Optional[str] = None,
    probe_load: bool = True,
    spinner: Optional[Spinner] = None,
    sleep: Optional[Callable[[float], None]] = None,
    hsmp_reader: Optional[Callable[..., hsmp_mod.HsmpRead]] = None,
) -> CheckResult:
    """Seams resolve at call time (module attributes): tests patch spin / time.sleep / hsmp.read."""
    spinner = spinner or spin
    sleep = sleep or time.sleep
    hsmp_reader = hsmp_reader or hsmp_mod.read
    proc_root = proc_root or PROC_ROOT
    sockets = discover(sysfs_root)
    if not sockets:
        return CheckResult("cpu", Status.SKIPPED, note=f"no CPUs under {sysfs_root}/devices/system/cpu")
    sample_all(sockets, sysfs_root)
    if probe_load:
        probe(sockets, sysfs_root, spinner=spinner, sleep=sleep)
    temperatures(sockets, sysfs_root)
    picks = {pkg: s.probe_cpu if s.probe_cpu is not None else s.cpus[-1] for pkg, s in sockets.items()}
    hs = hsmp_reader(sorted(sockets), apic_ids(picks, proc_root))
    family, model = cpu_family_model(proc_root)
    release = kernel_release()
    if not hs.available and hs.kind == "not_loaded" and hsmp_mod.kernel_too_old(family, model, release):
        hs = hsmp_mod.HsmpRead(False, hsmp_mod.TOO_OLD.format(release=release), kind="kernel_too_old")
    data: Dict[str, object] = {
        "sockets": [s.to_dict() for s in sockets.values()],
        "hsmp": hs.to_dict(),
        "probe": probe_load,
        "cpu_family": family,
        "cpu_model": model,
        "kernel": release,
    }
    findings = judge(sockets, hs, probe_load)
    return CheckResult("cpu", Status.RAN, findings, data)


def clock(s: Socket) -> Optional[int]:
    """The best measured clock of a socket: the probe, else a busy sample."""
    return s.probe_mhz if s.probe_mhz is not None else s.busy_max_mhz


# A passive sample comes from whatever CPU happened to be running: under a lightly loaded governor
# (schedutil) it can sit at the lowest P-state, the OS floor, quite legitimately. Only a value far
# below that floor says the hardware is holding the CPU down; the probe (a CPU kept 100% busy) is
# needed for the "slower than the other sockets" comparison.
PASSIVE_FLOOR_FRACTION = 0.75
PROBE_FLOOR_FRACTION = 0.9


def judge(sockets: Dict[int, Socket], hs: hsmp_mod.HsmpRead, probe_load: bool) -> List[Finding]:
    findings: List[Finding] = []
    clocks = {p: clock(s) for p, s in sockets.items()}
    probes = [s.probe_mhz for s in sockets.values() if s.probe_mhz is not None]
    best = max(probes, default=None)
    hs_by = {h.socket: h for h in hs.sockets}
    for pkg, s in sockets.items():
        c = clocks[pkg]
        probed = s.probe_mhz is not None
        floor = _mhz(s.hw_min_khz)
        reasons = []
        fraction = PROBE_FLOOR_FRACTION if probed else PASSIVE_FLOOR_FRACTION
        if c is not None and floor and c < fraction * floor:
            reasons.append(f"below the lowest clock the OS can request ({floor} MHz)")
        if probed and c is not None and best and len(probes) > 1 and c < 0.5 * best:
            reasons.append(f"under half of the fastest socket ({best} MHz)")
        h = hs_by.get(pkg)
        srcs = list(h.values.get("freq_limit_sources") or []) if h else []
        ev: Dict[str, object] = {
            "socket": pkg,
            "cpus": cpulist(s.cpus),
            "measured_mhz": c,
            "os_min_mhz": floor,
            "fastest_socket_mhz": best,
        }
        if h:
            ev.update(
                {
                    k: h.values.get(k)
                    for k in (
                        "freq_limit_mhz",
                        "freq_limit_sources",
                        "prochot",
                        "fmax_mhz",
                        "fmin_mhz",
                        "power_limit_w",
                        "socket_power_w",
                    )
                }
            )
        if reasons:
            src_txt = f"; the CPU reports limit source(s): {', '.join(srcs)}" if srcs else ""
            if h and srcs:
                action = (
                    "Send this output to Provocative support. Do not reboot or power-cycle first: "
                    "the limit source is evidence and a restart may clear it."
                )
            elif hs.kind == "kernel_too_old":
                action = (
                    "This kernel cannot read the CPU's own limit report on this CPU (AMD EPYC 9005 needs "
                    "Linux 6.9 or newer; loading amd_hsmp fails whatever the BIOS says). Send this output "
                    "to Provocative support. Do not reboot first: a restart may clear the evidence."
                )
            elif hs.available:
                action = (
                    "Send this output to Provocative support (HSMP gave no limit source for this socket)."
                )
            else:
                action = (
                    "To see WHY (PROCHOT, VRHOT, power limit, an agent's cap) a human must decide to load "
                    "AMD's HSMP driver (`sudo modprobe amd_hsmp`; it changes no setting); then run "
                    "`sudo provocative cpu` again and send the output to Provocative support. Do not "
                    "reboot first: a restart may clear the evidence."
                )
            findings.append(
                Finding(
                    Severity.CRIT,
                    "CPU-SOCKET-CLOCK-CLAMPED",
                    COMPONENT,
                    f"socket {pkg} (CPUs {cpulist(s.cpus)}) runs at {c} MHz "
                    + ("under load: " if probed else "(its busiest CPUs, no probe): ")
                    + " and ".join(reasons)
                    + src_txt,
                    action,
                    ev,
                )
            )
        if h and h.values.get("prochot"):
            findings.append(
                Finding(
                    Severity.CRIT,
                    "CPU-PROCHOT-ACTIVE",
                    COMPONENT,
                    f"socket {pkg}: PROCHOT is asserted (the CPU is told to throttle)",
                    "Send this output to Provocative support; PROCHOT comes from the board "
                    "(voltage regulator, power supply or management controller).",
                    ev,
                )
            )
        for src in srcs:
            sev = BAD_SOURCES.get(src)
            if sev is not None and not (src == "PROCHOT" and h and h.values.get("prochot")):
                findings.append(
                    Finding(
                        sev,
                        "CPU-FREQ-LIMIT-SOURCE",
                        COMPONENT,
                        f"socket {pkg}: frequency limited to {h.values.get('freq_limit_mhz')} MHz "  # type: ignore[union-attr]
                        f"by {src}",
                        "Send this output to Provocative support.",
                        ev,
                    )
                )
        # bios_limit = the highest P-state _PPC allows; the boost clock (cpuinfo_max) is never in that table,
        # so compare with the table's top entry (acpi-cpufreq); without a table there is nothing to compare.
        if s.bios_limit_khz and s.requested_khz and s.bios_limit_khz < max(s.requested_khz):
            findings.append(
                Finding(
                    Severity.INFO,
                    "CPU-BIOS-FREQ-LIMIT",
                    COMPONENT,
                    f"socket {pkg}: the firmware (_PPC) limits the OS to {_mhz(s.bios_limit_khz)} MHz",
                    "",
                    ev,
                )
            )
        if probe_load and c is None:
            findings.append(
                Finding(
                    Severity.INFO,
                    "CPU-CLOCK-UNMEASURED",
                    COMPONENT,
                    f"socket {pkg}: no measured clock ({s.probe_note or 'no busy CPU sampled'})",
                    "",
                    ev,
                )
            )
    policies = {(tuple(s.governors), s.max_khz) for s in sockets.values() if s.driver}
    if len(policies) > 1:
        findings.append(
            Finding(
                Severity.WARN,
                "CPU-POLICY-DIFFERS",
                COMPONENT,
                "sockets have different cpufreq governors or max frequency: "
                + "; ".join(
                    f"socket {p} {','.join(s.governors)} max {_mhz(s.max_khz)} MHz"
                    for p, s in sockets.items()
                ),
                "Check for a tuning tool that set one socket differently (cpupower, tuned).",
                {},
            )
        )
    if not hs.available and any(f.code == "CPU-SOCKET-CLOCK-CLAMPED" for f in findings):
        findings.append(
            Finding(
                Severity.INFO,
                "CPU-HSMP-UNAVAILABLE",
                COMPONENT,
                f"the CPU's own limit report could not be read: {hs.reason}",
                "",
                {},
            )
        )
    return findings


def table_rows(check_result: CheckResult) -> List[List[str]]:
    rows: List[List[str]] = []
    hs = check_result.data.get("hsmp") or {}
    hs_by = {h["socket"]: h for h in hs.get("sockets", [])} if isinstance(hs, dict) else {}
    for s in check_result.data.get("sockets", []):  # type: ignore[union-attr]
        h = hs_by.get(s["package"], {})
        measured = s["probe_mhz"] if s["probe_mhz"] is not None else s["busy_max_mhz"]
        limit = (
            f"{h.get('freq_limit_mhz')} MHz ({', '.join(h.get('freq_limit_sources') or []) or 'no source'})"
            if h.get("freq_limit_mhz") is not None
            else "-"
        )
        rows.append(
            [
                str(s["package"]),
                s["cpus"],
                f"{measured} MHz" if measured is not None else "-",
                f"{s['cpufreq_driver'] or '-'} {','.join(s['governors']) or '-'} "
                f"{s['scaling_min_mhz']}-{s['scaling_max_mhz']} (hw max {s['hw_max_mhz']})",
                f"{s['temp_c']:.0f} C" if s["temp_c"] is not None else "-",
                limit,
                "yes" if h.get("prochot") else ("no" if "prochot" in h else "-"),
                f"{h.get('socket_power_w')}/{h.get('power_limit_w')} W"
                if h.get("socket_power_w") is not None
                else "-",
            ]
        )
    return rows


TABLE_HEADER = [
    "SOCKET",
    "CPUS",
    "MEASURED",
    "OS POLICY (MHz)",
    "TEMP",
    "CPU LIMIT (source)",
    "PROCHOT",
    "POWER/LIMIT",
]
