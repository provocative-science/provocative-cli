"""NVLink: link state, speed and error counters per GPU, link and lane.

Sources: ``nvidia-smi nvlink --status`` and ``--errorcounters`` (both only read). The output
differs per generation and driver branch, so the parser keeps every ``Link N: <name>: <count>``
line under the name nvidia-smi prints, and anything absent stays absent instead of becoming 0:

* NVLink 4 and earlier: Replay, Recovery and CRC errors;
* NVLink 5: packet, recovery, effective and symbol errors (nvidia-smi 560), FEC bins (570),
  raw errors per lane (595), PLR retries (610), per the nvidia-smi changelog.

What the counters mean here follows NVIDIA's own tools and documents:

* link counts and minimum speeds: docs.nvidia.com/health-validation/reference/checks/nvlink;
* recovery and packet errors "should be 0" in DCGM's NVLink health watch, which looks at how much
  they grow, as ``--sample`` does;
* NVIDIA publishes no limit for *corrected* errors (raw errors per lane, FEC bins). They are only
  ever INFO here: the rate, next to the other lanes of the same host.
"""

from __future__ import annotations

import re
import statistics
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..model import CheckResult, Finding, Severity, Status
from ..runner import Runner
from . import smi
from .health import fabric_findings, no_driver, smi_failed

STATUS_CMD = ["nvidia-smi", "nvlink", "--status"]
COUNTERS_CMD = ["nvidia-smi", "nvlink", "--errorcounters"]
MAX_SAMPLE_S = 300

# Boards on which every link is wired: (name pattern, links per GPU, NVIDIA's minimum GB/s per link).
# Cards joined by a bridge (NVL, PCIe) list links that are never connected: for those, and for
# models not listed here, the GPUs of the same model in this host are compared with each other.
MODELS: Tuple[Tuple[str, int, Optional[float]], ...] = (
    (r"\bG?B300\b", 18, 53.125),
    (r"\bGB200\b", 18, 53.125),
    (r"\bB200\b", 18, 50.0),
    (r"\bH100\b", 18, 26.562),
    (r"\bH200\b", 18, None),
    (r"\bA100-SXM", 12, None),
)
_BRIDGED = re.compile(r"NVL|PCI", re.I)

# Counter names as nvidia-smi prints them, lower case.
FAILED = "link recovery failed events"
RECOVERED = "link recovery successful events"
RECOVERY_TOTALS = ("total link recovery events", "recovery errors")
ERRORS = ("malformed packet errors", "buffer overrun errors", "rx errors", "rx remote errors",
          "rx general errors", "local link integrity errors", "tx discards", "effective errors",
          "symbol errors")
RESENT = ("replay errors", "crc errors")
PLR_RETRY = "plr xmit retry blocks"
_LANE = re.compile(r"^raw errors lane (\d+)$")
_FEC = re.compile(r"^fec errors - (\d+)$")

# A counter that stands at one of these in both reads may have stopped counting.
_LIMITS = (2 ** 32 - 1, 2 ** 63 - 1, 2 ** 64 - 1)
_SMALL_LIMITS = (255, 65535)  # only for counters that are normally 0

# Which lanes to name in the output. A display rule, NOT an error limit: a healthy host's busiest
# lane can be hundreds of times its median, so compare with the 99th percentile of the other lanes.
STANDOUT_FACTOR = 10
STANDOUT_MIN_RATE = 10.0  # per second
STANDOUT_MIN_TOTAL = 10000
NO_LIMIT = "NVIDIA publishes no limit for corrected errors, so this alone is not a fault"

_GPU_RE = re.compile(r"^\s*GPU\s+(\d+)\s*:\s*(.*?)\s*(?:\(UUID:.*)?$")
_LINK_RE = re.compile(r"^\s*Link\s+(\d+)\s*:\s*(.*?)\s*$")
_SPEED_RE = re.compile(r"(\d+(?:\.\d+)?)\s*GB/s", re.I)


@dataclass
class Link:
    link: int
    state: str = "unlisted"  # up, down, sleep, other (a state this version does not know), unlisted
    text: str = ""  # the state as nvidia-smi printed it
    speed: Optional[float] = None  # GB/s
    counters: Dict[str, int] = field(default_factory=dict)
    names: Dict[str, str] = field(default_factory=dict)  # lower case -> as printed
    rates: Dict[str, float] = field(default_factory=dict)  # per second, only with a sample
    climbed: Dict[str, int] = field(default_factory=dict)
    saturated: List[str] = field(default_factory=list)
    slow: bool = False
    report: bool = False

    def get(self, name: str) -> int:
        return self.counters.get(name, 0)

    def recoveries(self) -> int:
        """Recoveries that brought the link back (failed ones are counted separately)."""
        if RECOVERED in self.counters:
            return self.counters[RECOVERED]
        return max(0, max(self.get(n) for n in RECOVERY_TOTALS) - self.get(FAILED))

    def lanes(self) -> List[Tuple[int, str]]:
        return sorted((int(m.group(1)), n) for n in self.counters for m in [_LANE.match(n)] if m)

    def fec(self, values: Dict[str, Any]) -> Optional[float]:
        """Sum of the FEC bins from 1 up. Bin 0 grows on every healthy link: no error in it."""
        bins = [v for n, v in values.items() for m in [_FEC.match(n)] if m and int(m.group(1)) > 0]
        return sum(bins) if bins else None

    def to_dict(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {"link": self.link, "state": self.state, "nvidia_smi_state": self.text,
                             "speed_gbs": self.speed, "slow": self.slow,
                             "counters": {self.names.get(n, n): v for n, v in self.counters.items()}}
        if self.rates:
            d["per_second"] = {self.names.get(n, n): round(v, 4) for n, v in self.rates.items()}
        if self.saturated:
            d["at_limit"] = [self.names.get(n, n) for n in self.saturated]
        return d


@dataclass
class GpuLinks:
    gpu: smi.Gpu
    links: Dict[int, Link] = field(default_factory=dict)
    all_inactive: bool = False  # "Unable to retrieve NVLink information as all links are inActive"
    expected: Optional[int] = None
    expected_from: Optional[str] = None  # "model" or "same model in this host"
    counters_reset: bool = False

    @property
    def who(self) -> str:
        return self.gpu.label()

    @property
    def short(self) -> str:
        return self.gpu.label().split(" (")[0]

    @property
    def answered(self) -> bool:
        return bool(self.links) or self.all_inactive

    def count(self, state: str) -> int:
        return sum(1 for ln in self.links.values() if ln.state == state)

    @property
    def missing(self) -> int:
        """Links that should be up and are neither up, asleep nor in an unknown state."""
        have = self.count("up") + self.count("sleep") + self.count("other")
        return max(0, (self.expected or 0) - have)

    def evidence(self, **kw: Any) -> Dict[str, Any]:
        g = self.gpu
        return dict({"gpu_index": g.index, "bus_id": g.bus_id, "serial": g.serial,
                     "module_id": g.module_id}, **kw)


# --- parsing --------------------------------------------------------------------------------


def _parse_state(text: str) -> Tuple[str, Optional[float]]:
    low = text.lower()
    m = _SPEED_RE.search(text)
    speed = float(m.group(1)) if m else None
    if "inactive" in low or speed == 0:
        return "down", None
    if "sleep" in low:
        return "sleep", speed
    if speed is None or "disabled" in low:
        return "other", speed
    return "up", speed


def _sections(text: str) -> List[Tuple[int, str, List[str]]]:
    """(GPU index, GPU name, lines below it) for each ``GPU N: ...`` header."""
    out: List[Tuple[int, str, List[str]]] = []
    for raw in text.splitlines():
        m = _GPU_RE.match(raw)
        if m:
            out.append((int(m.group(1)), m.group(2), []))
        elif out and raw.strip():
            out[-1][2].append(raw)
    return out


def parse_status(text: str, gpus: List[smi.Gpu]) -> Dict[int, GpuLinks]:
    """``nvidia-smi nvlink --status``, keyed by GPU index. Every GPU gets an entry."""
    recs = {g.index: GpuLinks(g) for g in gpus}
    for index, name, lines in _sections(text):
        rec = recs.setdefault(index, GpuLinks(smi.Gpu(index=index, pci="", bus_id="-", name=name)))
        for raw in lines:
            m = _LINK_RE.match(raw)
            if m:
                state, speed = _parse_state(m.group(2))
                n = int(m.group(1))
                rec.links[n] = Link(n, state, m.group(2).strip("<>()"), speed)
            elif "all links are inactive" in raw.lower():
                rec.all_inactive = True
    return recs


Counters = Dict[int, Dict[int, Dict[str, int]]]  # GPU index -> link -> counter name -> value


def parse_counters(text: str) -> Counters:
    """``nvidia-smi nvlink --errorcounters``. Bit error rates are left out: nvidia-smi prints some
    of them encoded, and they are not counters. ``N/A`` and other non-numbers are left out too."""
    out: Counters = {}
    for index, _, lines in _sections(text):
        for raw in lines:
            m = _LINK_RE.match(raw)
            if not m or ":" not in m.group(2):
                continue
            name, value = (x.strip() for x in m.group(2).rsplit(":", 1))
            value = value.replace(",", "")
            if value.isdigit() and not re.search(r"\bBER\b", name, re.I):
                out.setdefault(index, {}).setdefault(int(m.group(1)), {})[name] = int(value)
    return out


# --- expectations -----------------------------------------------------------------------------


def model_spec(name: Optional[str]) -> Optional[Tuple[int, Optional[float]]]:
    if not name or _BRIDGED.search(name):
        return None
    for pattern, links, speed in MODELS:
        if re.search(pattern, name):
            return links, speed
    return None


def _set_expectations(recs: List[GpuLinks]) -> None:
    for r in recs:
        same = [x for x in recs if x.gpu.name == r.gpu.name]
        spec = model_spec(r.gpu.name)
        if spec:
            r.expected, r.expected_from = spec[0], "model"
        else:
            r.expected = max(x.count("up") for x in same) or None
            r.expected_from = "same model in this host" if r.expected else None
        speeds = [ln.speed for x in same for ln in x.links.values() if ln.state == "up" and ln.speed]
        floor = max(speeds + [spec[1] if spec and spec[1] else 0.0])
        for ln in r.links.values():
            ln.slow = ln.state == "up" and bool(ln.speed) and ln.speed < 0.99 * floor  # type: ignore[operator]


# --- counters -----------------------------------------------------------------------------------


def _attach(recs: Dict[int, GpuLinks], counters: Counters) -> None:
    for index, links in counters.items():
        if index not in recs:
            continue
        for n, values in links.items():
            ln = recs[index].links.setdefault(n, Link(n))
            for name, v in values.items():
                ln.counters[name.lower()] = v
                ln.names[name.lower()] = name


def _at_limit(name: str, value: int) -> bool:
    normally_zero = name in ERRORS + RESENT + RECOVERY_TOTALS + (FAILED, RECOVERED)
    return value in _LIMITS or (normally_zero and value in _SMALL_LIMITS)


def _apply_sample(recs: Dict[int, GpuLinks], first: Counters, elapsed: float) -> None:
    """Rates from two reads. A counter that went backwards means that the GPU's counters were reset
    (GPU reset, driver reload) or wrapped: then no rate of that GPU can be trusted."""
    for index, rec in recs.items():
        before = {n: {k.lower(): v for k, v in c.items()} for n, c in first.get(index, {}).items()}
        pairs = [(ln, name, before[n][name], now) for n, ln in rec.links.items() if n in before
                 for name, now in ln.counters.items() if name in before[n]]
        rec.counters_reset = any(now < was for _, _, was, now in pairs)
        for ln, name, was, now in pairs:
            if rec.counters_reset:
                ln.counters[name] = max(was, now)  # do not lose what the reset wiped
            elif was == now and _at_limit(name, now):
                ln.saturated.append(name)
            elif elapsed > 0:
                ln.rates[name] = (now - was) / elapsed
                if now > was:
                    ln.climbed[name] = now - was


@dataclass
class Corrected:
    """One comparable corrected-error count: a lane, or a whole link where lanes are not reported."""

    rec: GpuLinks
    link: Link
    lane: Optional[int]
    total: float
    rate: Optional[float]

    @property
    def where(self) -> str:
        lane = f" lane {self.lane}" if self.lane is not None else ""
        return f"{self.rec.short} link {self.link.link}{lane}"


def corrected_counts(recs: List[GpuLinks]) -> Tuple[str, str, List[Corrected]]:
    """(what is counted, what one entry is, entries): raw errors per lane, else FEC bins per link."""
    lanes = [Corrected(r, ln, lane, ln.counters[name], ln.rates.get(name))
             for r in recs for ln in r.links.values() for lane, name in ln.lanes()]
    if lanes:
        return "corrected raw errors", "lane", lanes
    links = [Corrected(r, ln, None, total, ln.fec(ln.rates))
             for r in recs for ln in r.links.values() for total in [ln.fec(ln.counters)] if total is not None]
    return "FEC-corrected blocks (bins 1 and up)", "link", links


def _p99(values: List[float]) -> float:
    return sorted(values)[int(0.99 * (len(values) - 1))]


def stand_out(values: List[float], minimum: float) -> List[int]:
    """Positions whose value is far above nearly all others (see STANDOUT_FACTOR)."""
    return [i for i, v in enumerate(values) if v >= minimum and len(values) > 1
            and v >= STANDOUT_FACTOR * _p99(values[:i] + values[i + 1:])]


# --- findings ---------------------------------------------------------------------------------


def _n(value: float) -> str:
    return f"{int(value):,}"


def _rate(value: float) -> str:
    if value == 0:
        return "0/s"
    return (f"{value:,.0f}/s" if value >= 10 else f"{value:.1f}/s" if value >= 1 else f"{value:.2g}/s")


def _some(items: List[str], limit: int = 6) -> str:
    return ", ".join(items[:limit]) + (f" and {len(items) - limit} more" if len(items) > limit else "")


def _link_ids(ids: List[int]) -> str:
    return ("link " if len(ids) == 1 else "links ") + ", ".join(str(i) for i in ids)


def _state_findings(r: GpuLinks) -> List[Finding]:
    f: List[Finding] = []
    links = sorted(r.links.values(), key=lambda x: x.link)
    up, who = r.count("up"), r.who
    if r.missing:
        down = [ln.link for ln in links if ln.state in ("down", "unlisted")]
        if r.expected_from == "model":
            down += [i for i in range(r.expected or 0) if i not in r.links]
        if not up:
            where = "no link is up" if r.answered else "nvidia-smi lists none for this GPU"
        else:
            where = "down: " + _link_ids(sorted(down)) if down else "the others are not listed"
        summary = f"{who}: {up} of {r.expected} NVLinks up ({where})"
        ev = r.evidence(links_up=up, links_expected=r.expected, expected_from=r.expected_from, down=down)
        if r.expected_from == "model":
            f.append(Finding(
                Severity.CRIT, "GPU-NVLINK-DOWN", who, summary,
                "Jobs that use NVLink on this GPU can fail or run slowly. Check its fabric state and "
                "nvidia-fabricmanager, then collect a bundle and contact your provider.", ev))
        else:
            f.append(Finding(
                Severity.WARN, "GPU-NVLINK-DOWN", who,
                summary + f"; another {r.gpu.name} in this host has {r.expected} up",
                "If these GPUs are joined by the same kind of NVLink bridge, a link or the bridge is "
                "not connected: collect a bundle and contact your provider.", ev))
        for ln in links:
            ln.report = ln.report or ln.state in ("down", "unlisted")
    slow = [ln for ln in links if ln.slow]
    if slow:
        speeds = sorted({ln.speed for ln in slow if ln.speed})
        f.append(Finding(
            Severity.WARN, "GPU-NVLINK-SLOW", who,
            f"{who}: {_link_ids([ln.link for ln in slow])} at {', '.join(f'{s:g}' for s in speeds)} GB/s, "
            "slower than the other links of this GPU model",
            "Collect a bundle and contact your provider with the GPU serial and link numbers.",
            r.evidence(links={ln.link: ln.speed for ln in slow})))
    odd = [ln for ln in links if ln.state == "other"]
    if odd:
        f.append(Finding(
            Severity.WARN, "GPU-NVLINK-STATE", who,
            f"{who}: " + _some([f"link {ln.link} is '{ln.text or 'without a state'}'" for ln in odd])
            + " (neither a speed nor inactive)",
            "Collect a bundle and contact your provider: this state is not normal operation.",
            r.evidence(states={ln.link: ln.text for ln in odd})))
    asleep = [ln for ln in links if ln.state == "sleep"]
    if asleep:
        f.append(Finding(
            Severity.INFO, "GPU-NVLINK-ASLEEP", who,
            f"{who}: {_link_ids([ln.link for ln in asleep])} asleep: a reduced link width is set on this "
            "host (nvidia-smi nvlink -gLWidth shows it), so NVLink bandwidth is lower",
            "", r.evidence(links=[ln.link for ln in asleep])))
    for ln in slow + odd + asleep:
        ln.report = True
    return f


def _counter_findings(r: GpuLinks, elapsed: Optional[float]) -> List[Finding]:
    f: List[Finding] = []
    links = sorted(r.links.values(), key=lambda x: x.link)
    who = r.who

    def listed(names: Tuple[str, ...], word: str = "",
               value: Callable[[Link, str], int] = Link.get) -> List[str]:
        out = []
        for ln in links:
            got = [(n, value(ln, n)) for n in names if value(ln, n)]
            if got:
                ln.report = True
                out.append(f"link {ln.link} " + " + ".join(
                    f"{word or ln.names[n]} {_n(v)}"
                    + (f" (+{_n(ln.climbed[n])} in the sample)" if n in ln.climbed else "") for n, v in got))
        return out

    since = "since the counters were last reset"
    failed = listed((FAILED,), "failed")
    if failed:
        f.append(Finding(
            Severity.WARN, "GPU-NVLINK-RECOVERY-FAILED", who,
            f"{who}: an NVLink went down and could not be recovered, {since}: {_some(failed)}",
            "Jobs that used NVLink on this GPU may have failed then. List the Xids "
            "(sudo provocative gpu xid), collect a bundle and contact your provider.",
            r.evidence(counts=failed)))
    recovered = listed((RECOVERED,), "recovered", lambda ln, _: ln.recoveries())
    if recovered:
        f.append(Finding(
            Severity.WARN, "GPU-NVLINK-RECOVERY", who,
            f"{who}: NVLink had to retrain after errors, {since}: {_some(recovered)}",
            "Run `sudo provocative gpu nvlink --sample 60` while jobs run to see whether it goes on; collect "
            "a bundle and contact your provider if it does.",
            r.evidence(counts=recovered)))
    errors = listed(ERRORS)
    if errors:
        f.append(Finding(
            Severity.WARN, "GPU-NVLINK-ERRORS", who,
            f"{who}: NVLink errors that error correction did not repair, {since}: {_some(errors)}",
            "These counters are normally 0. Run `sudo provocative gpu nvlink --sample 60` while jobs run to "
            "see whether they still rise; collect a bundle and contact your provider.",
            r.evidence(counts=errors)))
    resent = listed(RESENT + (PLR_RETRY,))
    if resent:
        f.append(Finding(
            Severity.INFO, "GPU-NVLINK-RESENT", who,
            f"{who}: NVLink data was damaged and sent again, {since}: {_some(resent)} "
            "(no data lost; it matters when it keeps rising)",
            "", r.evidence(counts=resent)))
    rising = {}
    for ln in links:
        totals = () if RECOVERED in ln.counters else RECOVERY_TOTALS  # the total repeats the parts
        watched = (FAILED, RECOVERED) + totals + ERRORS + RESENT
        got = {ln.names[n]: ln.climbed[n] for n in watched if n in ln.climbed}
        if got:
            rising[ln.link] = got
    if rising and elapsed:
        text = [f"link {k} {n} +{_n(d)} ({_rate(d / elapsed)})"
                for k, v in rising.items() for n, d in v.items()]
        f.append(Finding(
            Severity.CRIT if any(FAILED in ln.climbed for ln in links) else Severity.WARN,
            "GPU-NVLINK-CLIMBING", who,
            f"{who}: NVLink error counters rose during the {elapsed:.0f} s sample: {_some(text)}",
            "The link has errors right now. Collect a bundle and contact your provider with the GPU "
            "serial and link numbers.",
            r.evidence(rose=rising, seconds=round(elapsed, 1))))
    if r.counters_reset:
        f.append(Finding(
            Severity.INFO, "GPU-NVLINK-COUNTER-RESET", who,
            f"{who}: NVLink counters went backwards during the sample: they were reset (GPU reset, driver "
            "reload) or wrapped, so there are no rates for this GPU. Run the sample again",
            "", r.evidence()))
    stuck = [f"link {ln.link} {ln.names[n]} {_n(ln.get(n))}" for ln in links for n in ln.saturated]
    if stuck:
        for ln in links:
            ln.report = ln.report or bool(ln.saturated)
        f.append(Finding(
            Severity.INFO, "GPU-NVLINK-COUNTER-LIMIT", who,
            f"{who}: at the highest value the counter may be able to hold, so the real number can be higher "
            f"and no rate is known: {_some(stuck)}",
            "", r.evidence(counters=stuck)))
    return f


def _corrected_findings(recs: List[GpuLinks], elapsed: Optional[float],
                        data: Dict[str, Any]) -> List[Finding]:
    what, unit, items = corrected_counts(recs)
    if not items:
        return []
    f: List[Finding] = []
    data["corrected"] = {"counter": what, "per": unit, "entries": len(items),
                         "median_total": statistics.median(c.total for c in items)}
    named: List[Corrected] = []
    rated = sorted((c for c in items if c.rate is not None), key=lambda c: -(c.rate or 0))
    if elapsed and rated:
        rates = [c.rate or 0.0 for c in rated]
        named = [rated[i] for i in stand_out(rates, STANDOUT_MIN_RATE)]
        data["corrected"].update(
            seconds=round(elapsed, 1), median_per_second=round(statistics.median(rates), 4),
            highest=[{"where": c.where, "per_second": round(c.rate or 0, 4), "total": c.total}
                     for c in rated[:5]])
        scope = f"{len(rates)} {unit}s of this host" if len(rates) == len(items) else \
                f"{len(rates)} of this host's {len(items)} {unit}s (no rate is known for the others)"
        if rates[0] == 0:
            text = f"no {what} during the {elapsed:.0f} s sample on the {scope}"
        else:
            rest = f"; next highest {_rate(rates[1])}, median {_rate(statistics.median(rates))} " \
                   f"over the {scope}" if len(rates) > 1 else ""
            verdict = (f" Far above the other {unit}s: {_some([c.where for c in named])}." if named
                       else f" No {unit} stands out." if len(rates) > 1 else "")
            text = (f"{what} during the {elapsed:.0f} s sample: highest {rated[0].where} at "
                    f"{_rate(rates[0])}{rest}.{verdict} {NO_LIMIT}")
        f.append(Finding(Severity.INFO, "GPU-NVLINK-CORRECTED-RATE", rated[0].rec.who, text, "",
                         dict(data["corrected"])))
    totals = [c.total for c in items]
    for i in stand_out(totals, STANDOUT_MIN_TOTAL):
        c = items[i]
        c.link.report = True
        if c in named:
            continue
        now = (f"; {_rate(c.rate)} during the sample" if c.rate is not None else
               "; `sudo provocative gpu nvlink --sample 60` shows whether it still rises")
        others = totals[:i] + totals[i + 1:]
        f.append(Finding(
            Severity.INFO, "GPU-NVLINK-CORRECTED-TOTAL", c.rec.who,
            f"{c.where}: {_n(c.total)} {what} since the counters were last reset, far above this host's "
            f"other {unit}s (highest {_n(max(others))}, median {_n(statistics.median(others))}){now}. "
            f"{NO_LIMIT}",
            "", c.rec.evidence(link=c.link.link, lane=c.lane, total=c.total, per_second=c.rate)))
    for c in named:
        c.link.report = True
    return f


def _worst(r: GpuLinks) -> str:
    """The counter to look at first on this GPU, most serious kind first."""
    links = list(r.links.values())
    kinds: List[Callable[[Link], Tuple[int, str]]] = [
        lambda ln: (ln.get(FAILED), "failed recoveries"),
        lambda ln: (ln.recoveries(), "recoveries"),
        lambda ln: max(((ln.get(n), ln.names.get(n, n)) for n in ERRORS), key=lambda x: x[0]),
        lambda ln: max(((ln.get(n), ln.names.get(n, n)) for n in RESENT + (PLR_RETRY,)), key=lambda x: x[0]),
    ]
    for kind in kinds:
        top = max(((kind(ln), ln.link) for ln in links), key=lambda x: x[0][0], default=((0, ""), 0))
        if top[0][0]:
            return f"link {top[1]}: {_n(top[0][0])} {top[0][1]}"
    what, _, items = corrected_counts([r])
    if not items:
        return "all 0" if any(ln.counters for ln in links) else "-"
    c = max(items, key=lambda x: (x.rate or 0, x.total))
    if not c.total:
        return "all 0"
    lane = f" lane {c.lane}" if c.lane is not None else ""
    return f"link {c.link.link}{lane}: {_n(c.total)} {what.split(' (')[0]}" + (
        f", {_rate(c.rate)}" if c.rate is not None else "")


# --- the check --------------------------------------------------------------------------------


def _read_counters(runner: Runner, errors: List[str]) -> Counters:
    res = runner.run(COUNTERS_CMD)
    counters = parse_counters(res.stdout)
    if not res.ok:
        errors.append(res.describe_failure())
    elif not counters:
        errors.append(" ".join(COUNTERS_CMD) + ": no counters in its output")
    return counters


def check(runner: Runner, gpus: Optional[List[smi.Gpu]] = None, sample_s: Optional[float] = None,
          all_links: bool = False, sleep: Callable[[float], None] = time.sleep,
          clock: Callable[[], float] = time.monotonic) -> CheckResult:
    """gpus: from the gpu check when it ran in the same report (it then reports driver and fabric
    problems); None to read them here."""
    findings: List[Finding] = []
    standalone = gpus is None
    if gpus is None:
        early = no_driver("nvlink", runner)
        if early is not None:
            return early
        res = smi.collect(runner)
        if not res.gpus:
            return CheckResult("nvlink", Status.RAN, [smi_failed(res.errors)], {"errors": res.errors})
        gpus = res.gpus
        for g in gpus:
            findings.extend(fabric_findings(g))

    errors: List[str] = []
    data: Dict[str, Any] = {"errors": errors}
    status = runner.run(STATUS_CMD)
    recs = parse_status(status.stdout, gpus)
    wired = any(model_spec(r.gpu.name) for r in recs.values())
    if not any(r.answered for r in recs.values()):
        said = (status.stdout + status.stderr).lower()
        if not status.ok and (wired or standalone) and "not supported" not in said:
            return CheckResult("nvlink", Status.UNAVAILABLE, findings, data, note=status.describe_failure())
        if wired:
            return CheckResult("nvlink", Status.UNAVAILABLE, findings, data,
                               note="nvidia-smi lists no NVLinks although this GPU model has them")
        return CheckResult("nvlink", Status.SKIPPED, findings, data, note="no NVLink on these GPUs"
                           + ("" if status.ok else f" ({status.describe_failure()})"))

    t0 = clock()
    listed = any(r.links for r in recs.values())  # else every link is off: nothing to count
    counters = _read_counters(runner, errors) if listed else {}
    elapsed: Optional[float] = None
    first: Counters = {}
    if sample_s and counters:
        sleep(sample_s)
        t1 = clock()
        again = _read_counters(runner, errors)
        if again:
            first, counters, elapsed = counters, again, t1 - t0
        status = runner.run(STATUS_CMD)
        after = parse_status(status.stdout, gpus)
        if any(r.answered for r in after.values()):
            findings.extend(_changes(recs, after))
            recs = after
        else:  # an unanswered read is not "every link is down": keep the first one
            why = "no links listed" if status.ok else status.describe_failure()
            errors.append(f"second state read: {why}")
    ordered = [recs[i] for i in sorted(recs)]
    _set_expectations(ordered)
    _attach(recs, counters)
    if elapsed is not None:
        _apply_sample(recs, first, elapsed)
        data["sample_seconds"] = round(elapsed, 1)
    for r in ordered:
        findings.extend(_state_findings(r))
        findings.extend(_counter_findings(r, elapsed))
    findings.extend(_corrected_findings(ordered, elapsed, data))
    if listed and not counters:
        findings.append(Finding(Severity.INFO, "GPU-NVLINK-NO-COUNTERS", "gpu",
                                "NVLink error counters could not be read, so only state and speed were "
                                "checked: " + "; ".join(errors), "", {"errors": list(errors)}))
    data["gpus"] = [_gpu_dict(r, all_links) for r in ordered]

    note = ""
    if elapsed is not None:
        note = f"counters read twice, {elapsed:.0f} s apart"
    elif not any(r.expected for r in ordered):
        note = "no link is up: normal for cards without an NVLink bridge, a fault on SXM boards"
    if sample_s and listed and elapsed is None:
        return CheckResult("nvlink", Status.UNAVAILABLE, findings, data,
                           note="no sample: " + ("; ".join(errors) or "no counters"))
    return CheckResult("nvlink", Status.RAN, findings, data, note=note)


def _changes(before: Dict[int, GpuLinks], after: Dict[int, GpuLinks]) -> List[Finding]:
    """Links that were not up at the start of the sample and are at its end, or the reverse."""
    f: List[Finding] = []
    for index, r in after.items():
        old = before[index].links if index in before else {}
        changed = [f"link {n} {ln.text} -> {r.links[n].text if n in r.links else 'not listed'}"
                   for n, ln in sorted(old.items())
                   if (ln.state == "up") != (n in r.links and r.links[n].state == "up")]
        if changed:
            f.append(Finding(
                Severity.WARN, "GPU-NVLINK-STATE", r.who,
                f"{r.who}: NVLink state changed during the sample: {_some(changed)}",
                "The link is not stable. List the Xids (sudo provocative gpu xid), collect a bundle and "
                "contact your provider.", r.evidence(changed=changed)))
    return f


def _gpu_dict(r: GpuLinks, all_links: bool) -> Dict[str, Any]:
    g = r.gpu
    speeds = [ln.speed for ln in r.links.values() if ln.state == "up" and ln.speed]
    return {
        "index": g.index, "module_id": g.module_id, "bus_id": g.bus_id, "serial": g.serial, "name": g.name,
        "links_up": r.count("up"), "links_expected": r.expected, "expected_from": r.expected_from,
        "links_asleep": r.count("sleep"),
        "links_listed": sum(1 for ln in r.links.values() if ln.state != "unlisted"),
        "speed_min_gbs": min(speeds) if speeds else None, "speed_max_gbs": max(speeds) if speeds else None,
        "fabric_state": g.fabric_state, "fabric_status": g.fabric_status, "worst_counter": _worst(r),
        "links_shown": "all" if all_links else "only links with something to report",
        "links": [_link_dict(ln) for _, ln in sorted(r.links.items()) if all_links or ln.report],
    }


def _link_dict(ln: Link) -> Dict[str, Any]:
    def total(names: Tuple[str, ...]) -> Optional[int]:
        got = [ln.counters[n] for n in names if n in ln.counters]
        return sum(got) if got else None

    def corrected(values: Dict[str, Any]) -> Dict[str, Any]:
        lanes = {f"lane {i}": values[n] for i, n in ln.lanes() if n in values}
        fec = ln.fec(values)
        return lanes or ({"FEC": fec} if fec is not None else {})

    d = ln.to_dict()
    known = any(n in ln.counters for n in RECOVERY_TOTALS + (RECOVERED,))
    d.update(recovered=ln.recoveries() if known else None, failed=ln.counters.get(FAILED),
             errors=total(ERRORS), resent=total(RESENT + (PLR_RETRY,)), corrected=corrected(ln.counters),
             corrected_per_second={k: round(v, 4) for k, v in corrected(ln.rates).items()})
    return d


# --- text output -------------------------------------------------------------------------------


def _cell(value: Any) -> str:
    return "-" if value is None else f"{value:,}" if isinstance(value, int) else str(value)


def gpu_rows(data: Dict[str, Any]) -> Tuple[List[List[str]], List[str]]:
    rows = []
    for g in data.get("gpus") or []:
        lo, hi = g["speed_min_gbs"], g["speed_max_gbs"]
        links = f"{g['links_up']}/{g['links_expected'] or g['links_listed']}"
        fabric = g["fabric_state"]
        if fabric and (g["fabric_status"] or "success").lower() != "success":
            fabric += f"/{g['fabric_status']}"
        rows.append([
            str(g["index"]), _cell(g["module_id"]), _cell(g["serial"]),
            links + (f" ({g['links_asleep']} asleep)" if g["links_asleep"] else ""),
            "-" if lo is None else f"{lo:g} GB/s" if lo == hi else f"{lo:g}-{hi:g} GB/s",
            _cell(fabric), g["worst_counter"]])
    return rows, ["GPU", "SXM", "SERIAL", "LINKS UP", "SPEED", "FABRIC", "WORST COUNTER"]


def link_rows(data: Dict[str, Any]) -> Tuple[List[List[str]], List[str]]:
    header = ["GPU", "SXM", "LINK", "STATE", "RECOVERED", "FAILED", "ERRORS", "RESENT", "CORRECTED"]
    sampled = data.get("sample_seconds") is not None
    rows = []
    for g in data.get("gpus") or []:
        for ln in g["links"]:
            state = ln["nvidia_smi_state"] or ln["state"]
            total = ", ".join(f"{k}: {_n(v)}" for k, v in ln["corrected"].items())
            now = ", ".join(f"{k}: {_rate(v)}" for k, v in ln["corrected_per_second"].items())
            rows.append([str(g["index"]), _cell(g["module_id"]), str(ln["link"]),
                         state + (" (slow)" if ln["slow"] else ""), _cell(ln["recovered"]),
                         _cell(ln["failed"]), _cell(ln["errors"]), _cell(ln["resent"]), total or "-"]
                        + ([now or "-"] if sampled else []))
    return rows, header + (["CORRECTED NOW"] if sampled else [])
