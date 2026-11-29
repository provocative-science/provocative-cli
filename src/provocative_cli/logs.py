"""Reading the kernel log over a time window, from whichever source the host has.

Order of preference:

1. ``journalctl _TRANSPORT=kernel`` — covers previous boots when the journal is persistent;
2. ``dmesg --time-format iso`` — current boot only;
3. ``/var/log/kern.log`` and ``kern.log.1`` — classic syslog files.

Each line is returned with a parsed UTC timestamp when one could be read.
"""

from __future__ import annotations

import datetime as dt
import os
import re
from dataclasses import dataclass
from typing import Iterable, List, Optional, Tuple

from .runner import Runner

UTC = dt.timezone.utc

_DURATION = re.compile(r"^\s*(\d+)\s*([smhdw])\s*$", re.I)
_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}


def parse_duration(text: str) -> dt.timedelta:
    """'7d' / '24h' / '30m' / '2w' -> timedelta. Raises ValueError otherwise."""
    m = _DURATION.match(text or "")
    if not m:
        raise ValueError(f"not a duration: {text!r} (use e.g. 30m, 24h, 7d, 2w)")
    return dt.timedelta(seconds=int(m.group(1)) * _UNITS[m.group(2).lower()])


_ISO = re.compile(
    r"^(?P<date>\d{4}-\d{2}-\d{2})[T ](?P<time>\d{2}:\d{2}:\d{2})(?:[.,](?P<frac>\d+))?"
    r"(?P<tz>Z|[+-]\d{2}:?\d{2})?"
)
_SYSLOG = re.compile(r"^(?P<mon>[A-Z][a-z]{2}) +(?P<day>\d{1,2}) (?P<time>\d{2}:\d{2}:\d{2})")
_MONTHS = {m: i for i, m in enumerate(
    ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], 1)}


def parse_timestamp(line: str, now: Optional[dt.datetime] = None) -> Tuple[Optional[dt.datetime], str]:
    """Split a log line into (UTC timestamp or None, rest of line)."""
    m = _ISO.match(line)
    if m:
        frac = (m.group("frac") or "0")[:6].ljust(6, "0")
        base = dt.datetime.strptime(f"{m.group('date')} {m.group('time')}", "%Y-%m-%d %H:%M:%S")
        base = base.replace(microsecond=int(frac))
        tz = m.group("tz")
        if tz in (None, ""):
            ts = base.astimezone(UTC)  # naive -> treat as local time
        elif tz == "Z":
            ts = base.replace(tzinfo=UTC)
        else:
            sign = 1 if tz[0] == "+" else -1
            hh, mm = int(tz[1:3]), int(tz[-2:])
            off = dt.timedelta(hours=hh, minutes=mm) * sign
            ts = base.replace(tzinfo=dt.timezone(off)).astimezone(UTC)
        return ts, line[m.end():].lstrip()
    m = _SYSLOG.match(line)
    if m:
        now = now or dt.datetime.now(UTC)
        hh, mi, ss = (int(x) for x in m.group("time").split(":"))
        local = dt.datetime(now.year, _MONTHS[m.group("mon")], int(m.group("day")), hh, mi, ss)
        ts = local.astimezone(UTC)
        if ts > now + dt.timedelta(days=1):  # December lines read in January
            ts = local.replace(year=now.year - 1).astimezone(UTC)
        return ts, line[m.end():].lstrip()
    return None, line


@dataclass
class LogLine:
    ts: Optional[dt.datetime]
    text: str

    def iso(self) -> str:
        return self.ts.strftime("%Y-%m-%dT%H:%M:%SZ") if self.ts else "?"


@dataclass
class KernelLog:
    source: str  # journalctl | dmesg | kern.log | none
    lines: List[LogLine]
    since: dt.datetime
    note: str = ""
    # The oldest entry the journal still holds (`journalctl --list-boots`), when read. A journal
    # that starts after `since` cannot show what happened before; one that reaches back means an
    # empty stretch is a quiet kernel, not a rotated log.
    journal_first: Optional[dt.datetime] = None

    def coverage(self) -> str:
        """'complete', 'starts-late', 'current-boot' or 'unknown'."""
        if self.source == "journalctl" and self.journal_first is not None:
            return "complete" if self.journal_first <= self.since else "starts-late"
        if self.source == "dmesg":
            return "current-boot"
        return "unknown"

    def coverage_text(self) -> str:
        c = self.coverage()
        since = self.since.strftime("%Y-%m-%dT%H:%M:%SZ")
        if c == "complete":
            first = f"{self.journal_first:%Y-%m-%dT%H:%M:%SZ}"
            return f"the journal reaches back to {first}, before the window start"
        if c == "starts-late":
            return (f"the journal starts at {self.journal_first:%Y-%m-%dT%H:%M:%SZ}, after the window start "
                    f"({since}): anything older was rotated out and is not in this log")
        if c == "current-boot":
            return "dmesg covers the current boot only"
        return "how far back the log reaches is not known"


_BOOT_DATE = re.compile(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) UTC")


def journal_first_entry(runner: Runner) -> Optional[dt.datetime]:
    """The oldest entry in the journal: the earliest FIRST ENTRY of `journalctl --utc --list-boots`."""
    res = runner.run(["journalctl", "--utc", "--list-boots", "--no-pager"], timeout=60)
    if not res.ok:
        return None
    firsts = []
    for line in res.stdout.splitlines():
        dates = _BOOT_DATE.findall(line)
        if dates:
            firsts.append(dt.datetime.strptime(dates[0], "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC))
    return min(firsts) if firsts else None


def _parse_lines(text: str, since: dt.datetime) -> List[LogLine]:
    out: List[LogLine] = []
    for raw in text.splitlines():
        if not raw.strip() or raw.startswith("-- "):
            continue
        ts, rest = parse_timestamp(raw)
        if ts is not None and ts < since:
            continue
        out.append(LogLine(ts=ts, text=rest))
    return out


def read_kernel_log(
    runner: Runner,
    window: dt.timedelta,
    now: Optional[dt.datetime] = None,
    kern_log_paths: Optional[Iterable[str]] = None,
) -> KernelLog:
    now = now or dt.datetime.now(UTC)
    since = now - window
    notes: List[str] = []
    if runner.has("journalctl"):
        since_local = since.astimezone().strftime("%Y-%m-%d %H:%M:%S")
        for fmt in ("short-iso-precise", "short-iso"):
            res = runner.run(
                ["journalctl", "_TRANSPORT=kernel", "--no-pager", "-q", "-o", fmt,
                 "--since", since_local],
                timeout=120,
            )
            if res.ok and res.stdout.strip():
                return KernelLog("journalctl", _parse_lines(res.stdout, since), since,
                                 journal_first=journal_first_entry(runner))
            if res.ok:
                notes.append("journalctl returned no kernel lines (journal not readable or empty)")
                break
            notes.append(res.describe_failure())
    if runner.has("dmesg"):
        res = runner.run(["dmesg", "--time-format", "iso"], timeout=60)
        if res.ok and res.stdout.strip():
            return KernelLog("dmesg", _parse_lines(res.stdout, since), since,
                             note="dmesg covers the current boot only")
        notes.append(res.describe_failure() if not res.ok else "dmesg returned nothing")
    if kern_log_paths is None:
        kern_log_paths = [getattr(runner, "host_path", lambda x: x)(p)
                          for p in ("/var/log/kern.log.1", "/var/log/kern.log")]
    text = ""
    used = []
    for p in kern_log_paths:
        try:
            with open(p, encoding="utf-8", errors="replace") as fh:
                text += fh.read()
            used.append(os.path.basename(p))
        except OSError:
            continue
    if used:
        return KernelLog("kern.log", _parse_lines(text, since), since, note=", ".join(used))
    return KernelLog("none", [], since, note="; ".join(notes) or "no kernel log source readable")


RELEVANT = re.compile(
    r"NVRM|nvidia|Xid|nvlink|fabric|mlx5|mlx_|infiniband|\bib_|ibp\d|ipoib|rdma|"
    r"AER|PCIe Bus Error|Hardware Error|mce:|EDAC|Machine check",
    re.I,
)


_PROC = re.compile(r"(pid=[^,]*, name=)[^,]*")


def redact_process_names(text: str) -> str:
    """'pid=4242, name=train.py, ...' -> 'pid=4242, name=<redacted>, ...' (NVIDIA Xid lines)."""
    return _PROC.sub(r"\1<redacted>", text)


def relevant_lines(log: KernelLog) -> List[LogLine]:
    """Only the lines a GPU/IB support case needs (keeps unrelated customer data out)."""
    return [ln for ln in log.lines if RELEVANT.search(ln.text)]
