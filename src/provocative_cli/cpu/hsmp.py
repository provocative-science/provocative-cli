"""Read-only AMD HSMP (Host System Management Port) client over /dev/hsmp.

The kernel driver ``amd_hsmp`` creates /dev/hsmp (mode 0644). A file opened O_RDONLY may send
only GET messages: the kernel refuses every SET message on it (``hsmp_ioctl``, FMODE_READ case),
so nothing here can change a setting. Message ids and the 44-byte ``struct hsmp_message`` come
from <asm/amd_hsmp.h>; the frequency-limit source names (message 0x19, low 16 bits, bit 0
first) from AMD's E-SMI library (include/e_smi/e_smi.h, ``freqlimitsrcnames``).
"""

from __future__ import annotations

import errno
import os
import struct
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence

DEVICE = "/dev/hsmp"
IOCTL_CMD = 0xC02CF800  # _IOWR(0xF8, 0, struct hsmp_message); sizeof == 44
FMT = "<IHH8IH2x"  # msg_id, num_args, response_sz, args[8], sock_ind, padding

GET_SMU_VER = 0x02
GET_PROTO_VER = 0x03
GET_SOCKET_POWER = 0x04  # mW
GET_SOCKET_POWER_LIMIT = 0x06  # mW
GET_SOCKET_POWER_LIMIT_MAX = 0x07  # mW
GET_BOOST_LIMIT = 0x0A  # arg: APIC id -> MHz
GET_PROC_HOT = 0x0B
GET_CCLK_THROTTLE_LIMIT = 0x10  # MHz
GET_C0_PERCENT = 0x11
GET_SOCKET_FREQ_LIMIT = 0x19  # MHz[31:16] + source bits[15:0]
GET_SOCKET_FMAX_FMIN = 0x1C  # fmax MHz[31:16] + fmin MHz[15:0]

FREQ_LIMIT_SOURCES = (
    "cHTC-Active",
    "PROCHOT",
    "TDC Limit (CPU rail)",
    "PPT Limit",
    "OPN Max",
    "Reliability Limit",
    "APML Agent",
    "HSMP Agent",
    "VRHOT(Voltage Regulator Hot)",
    "TDC Limit (VDD_MEM_S3 rail)",
    "SOC and DIMM Power Limit",
)

assert struct.calcsize(FMT) == 44


def pack(msg_id: int, sock: int, args: Sequence[int] = (), response_sz: int = 1) -> bytearray:
    a = list(args) + [0] * (8 - len(args))
    return bytearray(struct.pack(FMT, msg_id, len(args), response_sz, *a, sock))


def unpack_args(buf: bytes) -> List[int]:
    return list(struct.unpack(FMT, bytes(buf))[3:11])


def sources(bits: int) -> List[str]:
    out = []
    for i in range(16):
        if bits & (1 << i):
            out.append(FREQ_LIMIT_SOURCES[i] if i < len(FREQ_LIMIT_SOURCES) else f"bit {i}")
    return out


def _w(key: str) -> Callable[[int], Dict[str, object]]:
    return lambda v: {key: round(v / 1000, 1)}  # mW -> W


SOCKET_READS = (
    ("prochot", GET_PROC_HOT, lambda v: {"prochot": bool(v)}),
    (
        "freq_limit",
        GET_SOCKET_FREQ_LIMIT,
        lambda v: {
            "freq_limit_mhz": v >> 16,
            "freq_limit_source_bits": v & 0xFFFF,
            "freq_limit_sources": sources(v & 0xFFFF),
        },
    ),
    ("fmax_fmin", GET_SOCKET_FMAX_FMIN, lambda v: {"fmax_mhz": v >> 16, "fmin_mhz": v & 0xFFFF}),
    ("cclk_throttle_limit", GET_CCLK_THROTTLE_LIMIT, lambda v: {"cclk_throttle_limit_mhz": v}),
    ("socket_power", GET_SOCKET_POWER, _w("socket_power_w")),
    ("power_limit", GET_SOCKET_POWER_LIMIT, _w("power_limit_w")),
    ("power_limit_max", GET_SOCKET_POWER_LIMIT_MAX, _w("power_limit_max_w")),
    ("c0_percent", GET_C0_PERCENT, lambda v: {"c0_percent": v}),
)


Transport = Callable[[int, bytearray], None]  # (fd, buffer) -> fills the buffer in place


def _ioctl(fd: int, buf: bytearray) -> None:
    import fcntl

    fcntl.ioctl(fd, IOCTL_CMD, buf, True)


@dataclass
class SocketHsmp:
    socket: int
    values: Dict[str, object] = field(default_factory=dict)
    errors: Dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, object]:
        return {"socket": self.socket, **self.values, "errors": self.errors}


@dataclass
class HsmpRead:
    available: bool
    reason: str = ""  # why not available
    kind: str = ""  # not_loaded | kernel_too_old | open_failed | no_answer (empty when available)
    proto_version: Optional[int] = None
    sockets: List[SocketHsmp] = field(default_factory=list)

    def to_dict(self) -> Dict[str, object]:
        return {
            "available": self.available,
            "reason": self.reason,
            "kind": self.kind,
            "proto_version": self.proto_version,
            "sockets": [s.to_dict() for s in self.sockets],
        }


TOO_OLD = (
    "this kernel ({release}) is older than Linux 6.9, whose amd_hsmp driver added AMD EPYC 9005 "
    "(family 1Ah, models 00h-0Fh) support: on this CPU `modprobe amd_hsmp` fails with "
    '"Connection timed out" whatever the BIOS says, so the CPU\'s limit source cannot be read here. '
    "It needs Linux 6.9 or newer (on Ubuntu 24.04: the HWE kernel)"
)


def kernel_too_old(cpu_family: Optional[int], cpu_model: Optional[int], release: str) -> bool:
    """AMD family 1Ah models 00h-0Fh use another HSMP message-ID register than older EPYCs; the
    amd_hsmp driver learned it in Linux 6.9 (commit d2bf1151). Ubuntu 6.8.0-149's module lacks it."""
    if cpu_family != 0x1A or cpu_model is None or cpu_model > 0x0F:
        return False
    import re

    m = re.match(r"(\d+)\.(\d+)", release or "")
    return bool(m) and (int(m.group(1)), int(m.group(2))) < (6, 9)


def _why(exc: OSError) -> str:
    names = {
        errno.EINVAL: "not supported by this CPU/driver (EINVAL)",
        errno.EOPNOTSUPP: "not supported (EOPNOTSUPP)",
        errno.ENODEV: "no such socket (ENODEV)",
        errno.ETIMEDOUT: "the SMU did not answer (ETIMEDOUT)",
        errno.EPERM: "refused by the driver (EPERM)",
        errno.EACCES: "permission denied (EACCES)",
    }
    return names.get(exc.errno or 0, f"{type(exc).__name__}: {exc}")


def read(
    sockets: Sequence[int],
    apic_ids: Optional[Dict[int, int]] = None,
    device: str = DEVICE,
    transport: Optional[Transport] = None,
    opener: Optional[Callable[[str], int]] = None,
    closer: Optional[Callable[[int], None]] = None,
) -> HsmpRead:
    """GET messages for every socket. ``apic_ids``: socket -> APIC id of a core to read its boost limit."""
    if not os.path.exists(device) and opener is None:
        return HsmpRead(
            False,
            f"{device} not present: the amd_hsmp kernel driver is not loaded "
            "(or HSMP is disabled in the BIOS)",
            kind="not_loaded",
        )
    try:
        fd = (opener or (lambda p: os.open(p, os.O_RDONLY)))(device)
    except OSError as exc:
        return HsmpRead(False, f"cannot open {device} read-only: {_why(exc)}", kind="open_failed")
    call = transport or _ioctl
    out = HsmpRead(True)
    try:

        def get(msg: int, sock: int, args: Sequence[int] = ()) -> int:
            buf = pack(msg, sock, args)
            call(fd, buf)
            return unpack_args(buf)[0]

        try:
            out.proto_version = get(GET_PROTO_VER, sockets[0] if sockets else 0)
        except OSError as exc:
            return HsmpRead(False, f"HSMP protocol version unreadable: {_why(exc)}", kind="no_answer")
        for s in sockets:
            sh = SocketHsmp(s)
            out.sockets.append(sh)
            for name, msg, conv in SOCKET_READS:
                try:
                    sh.values.update(conv(get(msg, s)))
                except OSError as exc:
                    sh.errors[name] = _why(exc)
            if apic_ids and s in apic_ids:
                try:
                    sh.values.update(
                        {
                            "boost_limit_mhz": get(GET_BOOST_LIMIT, s, (apic_ids[s],)),
                            "boost_limit_apic_id": apic_ids[s],
                        }
                    )
                except OSError as exc:
                    sh.errors["boost_limit"] = _why(exc)
    finally:
        (closer or os.close)(fd)
    return out
