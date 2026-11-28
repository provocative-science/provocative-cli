"""The far end of a host IB port: which switch and port it lands on, and that port's counters.

Uses only in-band management queries from this host (no switch login needed):

* ``smpquery -D nodeinfo 0,<port>`` (directed route, one hop out of the local port) gives the
  neighbour's GUID, type, device id and *LocalPort* — the switch port we are plugged into;
* ``smpquery -D portinfo 0,<port> 0`` gives the switch's LID;
* ``perfquery`` reads that switch port's error counters by LID;
* ``mlxlink -d lid-<LID>,<ca>,<port>`` reads its optics/BER (needs NVIDIA MFT).

All of these need access to /dev/infiniband/umad* (normally root).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from ..runner import Runner
from . import parse

PERF_KEYS = (
    "SymbolErrorCounter",
    "LinkErrorRecoveryCounter",
    "LinkDownedCounter",
    "PortRcvErrors",
    "PortRcvRemotePhysicalErrors",
    "PortRcvSwitchRelayErrors",
    "PortXmitDiscards",
    "PortXmitConstraintErrors",
    "PortRcvConstraintErrors",
    "LocalLinkIntegrityErrors",
    "ExcessiveBufferOverrunErrors",
    "VL15Dropped",
    "PortXmitWait",
)


@dataclass
class Peer:
    node_type: Optional[str] = None
    node_guid: Optional[str] = None
    node_desc: Optional[str] = None
    devid: Optional[int] = None
    port: Optional[int] = None  # the neighbour's port number facing us
    lid: Optional[int] = None
    counters: Dict[str, int] = field(default_factory=dict)
    mlxlink: Optional[parse.Mlxlink] = None
    mlxlink_cmd: Optional[str] = None
    raw: Dict[str, str] = field(default_factory=dict)
    errors: List[str] = field(default_factory=list)

    @property
    def is_switch(self) -> bool:
        return (self.node_type or "").lower().startswith("switch")

    @property
    def location(self) -> str:
        if self.port is None:
            return "unknown"
        desc = self.node_desc or "?"
        if not self.is_switch:
            return (f"host adapter {desc} [{self.node_guid}] LID {self.lid} port {self.port} "
                    "(back-to-back, no switch)")
        where = parse.cage_label(self.port, self.devid)
        return f"{desc} [{self.node_guid}] LID {self.lid} port {self.port} ({where})"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "node_type": self.node_type,
            "node_guid": self.node_guid,
            "node_desc": self.node_desc,
            "devid": hex(self.devid) if self.devid is not None else None,
            "port": self.port,
            "port_label": parse.cage_label(self.port, self.devid) if self.port else None,
            "lid": self.lid,
            "counters": self.counters,
            "mlxlink": self.mlxlink.to_dict() if self.mlxlink else None,
            "mlxlink_cmd": self.mlxlink_cmd,
            "errors": self.errors,
        }


def probe(runner: Runner, ca: str, port: int, with_mlxlink: bool = True) -> Peer:
    peer = Peer()
    base = ["-C", ca, "-P", str(port)]
    path = f"0,{port}"  # directed route: leave this node through the port being checked
    if not runner.has("smpquery"):
        peer.errors.append("smpquery not installed (package infiniband-diags)")
        return peer
    ni = runner.run(["smpquery"] + base + ["-D", "nodeinfo", path], timeout=20)
    peer.raw["nodeinfo"] = ni.stdout
    if not ni.ok:
        peer.errors.append(ni.describe_failure())
        return peer
    info = parse.parse_dotted(ni.stdout)
    peer.node_type = info.get("NodeType")
    peer.node_guid = info.get("Guid") or info.get("NodeGuid")
    peer.devid = parse.dotted_int(info, "DevId")
    peer.port = parse.dotted_int(info, "LocalPort")

    nd = runner.run(["smpquery"] + base + ["-D", "nodedesc", path], timeout=20)
    peer.raw["nodedesc"] = nd.stdout
    if nd.ok:
        desc = parse.parse_dotted(nd.stdout)
        peer.node_desc = next(iter(desc.values()), None) if desc else None
    # A switch's LID is on its management port 0; a host adapter cabled back-to-back has its
    # own LID on the port facing us.
    lid_port = "0" if (peer.node_type or "").lower().startswith("switch") else str(peer.port or 1)
    pi = runner.run(["smpquery"] + base + ["-D", "portinfo", path, lid_port], timeout=20)
    peer.raw[f"portinfo{lid_port}"] = pi.stdout
    if pi.ok:
        lid = parse.dotted_int(parse.parse_dotted(pi.stdout), "Lid")
        peer.lid = lid if lid else None  # LID 0: no subnet manager has assigned one
        if not lid:
            peer.errors.append("the far end has no LID (no subnet manager on this link?): counters not read")
    else:
        peer.errors.append(pi.describe_failure())
    if peer.lid is None or peer.port is None:
        return peer

    if runner.has("perfquery"):
        pq = runner.run(["perfquery"] + base + [str(peer.lid), str(peer.port)], timeout=20)
        peer.raw["perfquery"] = pq.stdout
        if pq.ok:
            vals = parse.parse_dotted(pq.stdout)
            for k in PERF_KEYS:
                v = parse.dotted_int(vals, k)
                if v is not None:
                    peer.counters[k] = v
        else:
            peer.errors.append(pq.describe_failure())
    else:
        peer.errors.append("perfquery not installed (package infiniband-diags)")

    if with_mlxlink and not peer.is_switch:
        pass  # the host at the other end is read by running provocative there
    elif with_mlxlink:
        tool = parse.link_tool(runner)
        if tool:
            arg = parse.mlxlink_port_arg(peer.port, peer.devid)
            cmd = [tool, "-d", f"lid-{peer.lid},{ca},{port}", "-p", arg, "-m", "-e", "-c"]
            peer.mlxlink_cmd = " ".join(cmd)
            ml = runner.run(cmd, timeout=90)
            peer.raw["mlxlink"] = parse.strip_ansi(ml.stdout)
            if ml.ok or ml.stdout.strip():
                peer.mlxlink = parse.parse_mlxlink(ml.stdout)
            if not ml.ok:
                peer.errors.append(ml.describe_failure())
        else:
            peer.errors.append("neither mlxlink (NVIDIA MFT) nor mstlink (mstflint) installed; "
                               "switch-side optics not read")
    return peer
