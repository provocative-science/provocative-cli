"""Record IB link flaps as they happen: poll sysfs and timestamp every state/counter change.

Cheap enough to leave running in tmux for hours (one sysfs read per port per interval).
"""

from __future__ import annotations

import datetime as dt
import json
import time
from typing import IO, Callable, Dict, List, Optional, Tuple

from . import sysfs

WATCHED = ("link_downed", "link_error_recovery", "symbol_error")


def _snap(ports: List[sysfs.IbPort]) -> Dict[str, Tuple]:
    return {
        p.name: (p.state, p.phys_state, p.rate) + tuple(p.counters.get(k) for k in WATCHED)
        for p in ports
    }


def watch(
    out: IO[str],
    interval: float = 5.0,
    duration: float = 3600.0,
    selector: Optional[str] = None,
    sysfs_root: str = "/sys",
    as_json: bool = False,
    clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.timezone.utc),
    sleep: Callable[[float], None] = time.sleep,
) -> List[Dict[str, object]]:
    def ports() -> List[sysfs.IbPort]:
        allp = sysfs.discover(sysfs_root)
        chosen = sysfs.find(allp, selector) if selector else [p for p in allp if p.is_ib]
        return chosen

    def emit(ev: Dict[str, object]) -> None:
        if as_json:
            out.write(json.dumps(ev) + "\n")
        else:
            changes = ", ".join(f"{k} {v[0]} -> {v[1]}" for k, v in ev["changes"].items())  # type: ignore[union-attr]
            out.write(f"{ev['ts']}  {ev['port']}: {changes}\n")
        out.flush()

    start = clock()
    first = ports()
    prev = _snap(first)
    base = dict(prev)
    names = ("state", "phys_state", "rate") + WATCHED
    if not as_json:
        out.write(f"{start:%Y-%m-%dT%H:%M:%SZ}  watching {len(prev)} port(s) every {interval:g}s "
                  f"for {duration:g}s (Ctrl-C to stop)\n")
        for name, vals in sorted(prev.items()):
            out.write(f"    {name}: state {vals[0]} / {vals[1]}, {vals[2]}, link_downed {vals[3]}\n")
        out.flush()
    events: List[Dict[str, object]] = []
    if interval <= 0:
        raise ValueError("interval must be positive")
    polls = max(1, int(round(duration / interval)))
    try:
        for _ in range(polls):
            sleep(interval)
            now = clock()
            cur = _snap(ports())
            for name in sorted(set(prev) | set(cur)):
                a, b = prev.get(name), cur.get(name)
                if a == b:
                    continue
                a = a or (None,) * len(names)
                b = b or (None,) * len(names)
                changes = {n: (x, y) for n, x, y in zip(names, a, b) if x != y}
                ev = {"ts": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "port": name, "changes": changes}
                events.append(ev)
                emit(ev)
            prev = cur
    except KeyboardInterrupt:
        pass
    if not as_json:
        out.write(f"{clock():%Y-%m-%dT%H:%M:%SZ}  done: {len(events)} change(s)\n")
        for name, vals in sorted(prev.items()):
            b = base.get(name)
            if b and vals[3] is not None and b[3] is not None and vals[3] != b[3]:
                out.write(f"    {name}: link_downed {b[3]} -> {vals[3]}\n")
    return events
