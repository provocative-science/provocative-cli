"""`provocative cpu`: per-socket clock, policy, temperature and HSMP limit source, on a fake sysfs tree.

No real CPU is loaded and /dev/hsmp is never opened: the busy-loop spinner, sleep and the HSMP
transport are fakes. The shapes follow a dual AMD EPYC 9555 host whose socket 0 ran at ~610 MHz
(acpi-cpufreq, P-states 1500/2300/3200 MHz, boost 4409 MHz) while socket 1 ran at 4.4 GHz.
"""

from __future__ import annotations

import errno
import os
import struct
from pathlib import Path
from typing import Dict, List, Optional

import pytest

from provocative_cli import cli
from provocative_cli.cpu import health, hsmp
from provocative_cli.model import EXIT_CRIT, EXIT_OK, Severity

TABLE = "3200000 2300000 1500000"


def make_cpu_tree(
    root: Path,
    sockets: int = 2,
    per: int = 4,
    cur: Optional[Dict[int, int]] = None,
    governor: Optional[Dict[int, str]] = None,
    bios_limit: int = 3200000,
) -> Path:
    base = root / "devices" / "system" / "cpu"
    n = sockets * per
    (base).mkdir(parents=True)
    (base / "online").write_text(f"0-{n - 1}\n")
    for cpu in range(n):
        d = base / f"cpu{cpu}"
        (d / "topology").mkdir(parents=True)
        (d / "topology" / "physical_package_id").write_text(f"{cpu // per}\n")
        f = d / "cpufreq"
        f.mkdir()
        vals = {
            "scaling_driver": "acpi-cpufreq",
            "scaling_governor": (governor or {}).get(cpu // per, "schedutil"),
            "scaling_min_freq": "1500000",
            "scaling_max_freq": "3200000",
            "cpuinfo_min_freq": "1500000",
            "cpuinfo_max_freq": "4409375",
            "bios_limit": str(bios_limit),
            "scaling_available_frequencies": TABLE,
            "scaling_cur_freq": str((cur or {}).get(cpu, 1500000)),
        }
        for k, v in vals.items():
            (f / k).write_text(v + "\n")
    for i in range(sockets):
        hw = root / "class" / "hwmon" / f"hwmon{i}"
        hw.mkdir(parents=True)
        (hw / "name").write_text("k10temp\n")
        (hw / "temp1_input").write_text(f"{45000 + 15000 * i}\n")
        dev = root / "devices" / "pci0000:00" / f"0000:00:{0x18 + i:02x}.3"
        dev.mkdir(parents=True)
        os.symlink(dev, hw / "device")
    return root


class Spinner:
    """Fake busy loops: while 'running', the pinned CPUs report the given measured clocks."""

    def __init__(self, root: Path, busy_khz: Dict[int, int]):
        self.root, self.busy_khz = root, busy_khz
        self.started: List[int] = []

    def __call__(self, cpus: List[int], seconds: float):
        self.started = list(cpus)
        for cpu in cpus:
            p = self.root / "devices" / "system" / "cpu" / f"cpu{cpu}" / "cpufreq" / "scaling_cur_freq"
            p.write_text(f"{self.busy_khz[cpu // 4]}\n")
        return lambda: None


def no_hsmp(sockets, apic_ids=None):
    return hsmp.HsmpRead(False, "/dev/hsmp not present: the amd_hsmp kernel driver is not loaded", kind="not_loaded")


def run_check(root: Path, busy: Dict[int, int], reader=no_hsmp, monkeypatch=None):
    if monkeypatch is not None:
        monkeypatch.setattr(os, "sched_getaffinity", lambda _pid: set(range(64)))
    return health.check(
        sysfs_root=str(root),
        proc_root=str(root),
        spinner=Spinner(root, busy),
        sleep=lambda _s: None,
        hsmp_reader=reader,
    )


def codes(result) -> Dict[str, Severity]:
    return {f.code: f.severity for f in result.findings}


def test_one_socket_clamped_below_the_os_floor(tmp_path, monkeypatch) -> None:
    root = make_cpu_tree(tmp_path)
    res = run_check(root, {0: 608213, 1: 4442390}, monkeypatch=monkeypatch)
    clamp = [f for f in res.findings if f.code == "CPU-SOCKET-CLOCK-CLAMPED"]
    assert len(clamp) == 1 and clamp[0].evidence["socket"] == 0
    assert "below the lowest clock the OS can request (1500 MHz)" in clamp[0].summary
    assert "under half of the fastest socket (4442 MHz)" in clamp[0].summary
    assert "modprobe amd_hsmp" in clamp[0].action and "Do not reboot" in clamp[0].action
    assert codes(res)["CPU-HSMP-UNAVAILABLE"] == Severity.INFO
    socks = res.data["sockets"]
    assert socks[0]["cpus"] == "0-3" and socks[0]["probe_mhz"] == 608 and socks[0]["probe_cpu"] == 3
    assert socks[1]["probe_mhz"] == 4442 and socks[1]["temp_c"] == 60.0


def test_idle_pstate_reports_are_not_measurements(tmp_path, monkeypatch) -> None:
    """A CPU that reports a P-state from the table (1500000) was not measured: no verdict from it."""
    root = make_cpu_tree(tmp_path)
    res = run_check(root, {0: 1500000, 1: 1500000}, monkeypatch=monkeypatch)
    assert "CPU-SOCKET-CLOCK-CLAMPED" not in codes(res)
    assert codes(res)["CPU-CLOCK-UNMEASURED"] == Severity.INFO


def test_healthy_host_is_ok(tmp_path, monkeypatch) -> None:
    root = make_cpu_tree(tmp_path)
    res = run_check(root, {0: 4401234, 1: 4442390}, monkeypatch=monkeypatch)
    assert res.findings == []


def test_ppc_limit_only_when_below_the_table_top(tmp_path, monkeypatch) -> None:
    res = run_check(make_cpu_tree(tmp_path), {0: 4401234, 1: 4442390}, monkeypatch=monkeypatch)
    assert "CPU-BIOS-FREQ-LIMIT" not in codes(res)  # bios_limit 3200 = top P-state, boost is not in it
    root2 = make_cpu_tree(tmp_path / "b", bios_limit=2300000)
    assert (
        codes(run_check(root2, {0: 2300123, 1: 2300456}, monkeypatch=monkeypatch))["CPU-BIOS-FREQ-LIMIT"]
        == Severity.INFO
    )


def test_policy_difference_between_sockets_warns(tmp_path, monkeypatch) -> None:
    root = make_cpu_tree(tmp_path, governor={0: "powersave", 1: "schedutil"})
    assert (
        codes(run_check(root, {0: 4401234, 1: 4442390}, monkeypatch=monkeypatch))["CPU-POLICY-DIFFERS"]
        == Severity.WARN
    )


# -- HSMP ---------------------------------------------------------------------------------------- #


class FakeHsmp:
    """Answers HSMP GET messages per socket from a table; records every message."""

    def __init__(self, answers: Dict[int, Dict[int, int]], fail: Optional[Dict[int, int]] = None):
        self.answers, self.fail, self.sent = answers, fail or {}, []
        self.opened_flags = None

    def opener(self, path: str) -> int:
        return 99

    def __call__(self, fd: int, buf: bytearray) -> None:
        msg, nargs, resp, *rest = struct.unpack(hsmp.FMT, bytes(buf))
        args, sock = rest[:8], rest[8]
        self.sent.append((msg, sock, tuple(args[:nargs])))
        if msg in self.fail:
            raise OSError(self.fail[msg], os.strerror(self.fail[msg]))
        value = self.answers[sock][msg]
        struct.pack_into("<I", buf, 8, value)


def clamped_hsmp(**kw) -> FakeHsmp:
    s0 = {
        hsmp.GET_PROTO_VER: 7,
        hsmp.GET_PROC_HOT: 1,
        hsmp.GET_SOCKET_FREQ_LIMIT: (600 << 16) | 0b10,
        hsmp.GET_SOCKET_FMAX_FMIN: (4400 << 16) | 400,
        hsmp.GET_CCLK_THROTTLE_LIMIT: 600,
        hsmp.GET_SOCKET_POWER: 123000,
        hsmp.GET_SOCKET_POWER_LIMIT: 360000,
        hsmp.GET_SOCKET_POWER_LIMIT_MAX: 400000,
        hsmp.GET_C0_PERCENT: 5,
        hsmp.GET_BOOST_LIMIT: 4400,
    }
    s1 = dict(s0)
    s1.update(
        {
            hsmp.GET_PROC_HOT: 0,
            hsmp.GET_SOCKET_FREQ_LIMIT: (4400 << 16) | 0b10000,
            hsmp.GET_CCLK_THROTTLE_LIMIT: 4400,
        }
    )
    return FakeHsmp({0: s0, 1: s1}, **kw)


def reader_with(fake: FakeHsmp):
    return lambda sockets, apic_ids=None: hsmp.read(
        sockets, apic_ids, transport=fake, opener=fake.opener, closer=lambda _fd: None
    )


def test_hsmp_names_the_limit_source(tmp_path, monkeypatch) -> None:
    root = make_cpu_tree(tmp_path)
    (root / "cpuinfo").write_text("".join(f"processor\t: {c}\napicid\t\t: {c * 2}\n\n" for c in range(8)))
    fake = clamped_hsmp()
    res = run_check(root, {0: 608213, 1: 4442390}, reader=reader_with(fake), monkeypatch=monkeypatch)
    c = codes(res)
    assert c["CPU-SOCKET-CLOCK-CLAMPED"] == Severity.CRIT and c["CPU-PROCHOT-ACTIVE"] == Severity.CRIT
    clamp = next(f for f in res.findings if f.code == "CPU-SOCKET-CLOCK-CLAMPED")
    assert "limit source(s): PROCHOT" in clamp.summary and "Do not reboot" in clamp.action
    h = res.data["hsmp"]["sockets"]
    assert h[0]["freq_limit_mhz"] == 600 and h[0]["freq_limit_sources"] == ["PROCHOT"]
    assert h[1]["freq_limit_sources"] == ["OPN Max"] and h[0]["socket_power_w"] == 123.0
    assert (hsmp.GET_BOOST_LIMIT, 0, (6,)) in fake.sent  # APIC id of CPU 3, the probed CPU of socket 0
    assert {m for m, _s, _a in fake.sent} <= {
        hsmp.GET_PROTO_VER,
        hsmp.GET_PROC_HOT,
        hsmp.GET_SOCKET_FREQ_LIMIT,
        hsmp.GET_SOCKET_FMAX_FMIN,
        hsmp.GET_CCLK_THROTTLE_LIMIT,
        hsmp.GET_SOCKET_POWER,
        hsmp.GET_SOCKET_POWER_LIMIT,
        hsmp.GET_SOCKET_POWER_LIMIT_MAX,
        hsmp.GET_C0_PERCENT,
        hsmp.GET_BOOST_LIMIT,
    }  # GET messages only


def test_hsmp_unsupported_message_is_recorded_not_fatal(tmp_path, monkeypatch) -> None:
    root = make_cpu_tree(tmp_path)
    fake = clamped_hsmp(fail={hsmp.GET_SOCKET_FMAX_FMIN: errno.EINVAL})
    res = run_check(root, {0: 608213, 1: 4442390}, reader=reader_with(fake), monkeypatch=monkeypatch)
    s0 = res.data["hsmp"]["sockets"][0]
    assert "fmax_fmin" in s0["errors"] and "EINVAL" in s0["errors"]["fmax_fmin"]
    assert s0["freq_limit_mhz"] == 600


def test_hsmp_opens_read_only(monkeypatch) -> None:
    flags = []
    monkeypatch.setattr(os.path, "exists", lambda p: True)
    monkeypatch.setattr(os, "open", lambda p, f: flags.append(f) or 7)
    monkeypatch.setattr(os, "close", lambda fd: None)
    fake = clamped_hsmp()
    out = hsmp.read([0], transport=fake)
    assert flags == [os.O_RDONLY] and out.available and out.proto_version == 7


def test_hsmp_struct_matches_the_kernel_header() -> None:
    assert struct.calcsize(hsmp.FMT) == 44
    buf = hsmp.pack(0x19, 1, [5])
    assert buf[:8] == bytes.fromhex("1900000001000100") and buf[40:42] == b"\x01\x00"
    assert hsmp.IOCTL_CMD == (3 << 30) | (44 << 16) | (0xF8 << 8)
    assert hsmp.sources(0b1_0000_0010) == ["PROCHOT", "VRHOT(Voltage Regulator Hot)"]
    assert hsmp.sources(1 << 13) == ["bit 13"]


def test_missing_device_says_how_to_get_it() -> None:
    out = hsmp.read([0], device="/nonexistent/hsmp")
    assert not out.available and "amd_hsmp" in out.reason


# -- CLI ------------------------------------------------------------------------------------------ #


def test_cli_cpu_result_line(tmp_path, monkeypatch, capsys) -> None:
    root = make_cpu_tree(tmp_path / "sys")
    (tmp_path / "etc").mkdir()
    monkeypatch.setattr(os, "sched_getaffinity", lambda _pid: set(range(64)))
    monkeypatch.setattr(health, "spin", Spinner(root, {0: 608213, 1: 4442390}))
    monkeypatch.setattr(health.time, "sleep", lambda _s: None)
    monkeypatch.setattr(health.hsmp_mod, "read", no_hsmp)
    monkeypatch.setattr(health, "PROC_ROOT", str(root))  # no cpuinfo: the runner's own CPU must not matter
    rc = cli.main(["cpu", "--sysfs-root", str(root), "--host-root", str(tmp_path)])
    out = capsys.readouterr().out
    assert rc == EXIT_CRIT
    last = out.strip().splitlines()[-1]
    assert last.startswith("RESULT: CRIT exit=3 crit=1 warn=0 info=1 sockets=2 clamped=0 hsmp=no ")
    assert 'next="a human loads amd_hsmp (sudo modprobe amd_hsmp), then: sudo provocative cpu"' in last
    assert "SOCKET" in out and "608 MHz" in out and "4442 MHz" in out


def test_cli_cpu_no_probe_runs_no_loop(tmp_path, monkeypatch, capsys) -> None:
    root = make_cpu_tree(tmp_path / "sys")
    (tmp_path / "etc").mkdir()

    def boom(*_a, **_k):
        raise AssertionError("busy loop started with --no-probe")

    monkeypatch.setattr(health, "spin", boom)
    monkeypatch.setattr(health.hsmp_mod, "read", no_hsmp)
    rc = cli.main(["cpu", "--no-probe", "--sysfs-root", str(root), "--host-root", str(tmp_path)])
    assert rc == EXIT_OK
    assert "RESULT: OK" in capsys.readouterr().out


def test_bundle_keeps_only_thermal_and_mce_interrupt_rows() -> None:
    from provocative_cli.capture import filter_interrupts

    text = ("           CPU0       CPU1\n  0:         33          0   IO-APIC   2-edge      timer\n"
            "THR:          0          0   Threshold APIC interrupts\n"
            "MCE:          0          0   Machine check exceptions\n"
            "MCP:       4306       4306   Machine check polls\n"
            "LOC:  123456789  123456789   Local timer interrupts\n")
    out = filter_interrupts(text)
    assert out.splitlines()[0].split() == ["CPU0", "CPU1"]
    assert [ln.split(":")[0].strip() for ln in out.splitlines()[1:]] == ["THR", "MCE", "MCP"]


def test_no_probe_low_load_socket_is_not_clamped(tmp_path, monkeypatch) -> None:
    """Without the probe, a lightly loaded socket at the governor's lowest step (1500 MHz measured)
    is normal, even next to a busy socket at 3700 MHz. Found on a real host with v0.3.0."""
    root = make_cpu_tree(tmp_path, cur={0: 3700077, 5: 1499812})
    res = health.check(sysfs_root=str(root), proc_root=str(root), probe_load=False, hsmp_reader=no_hsmp)
    assert "CPU-SOCKET-CLOCK-CLAMPED" not in codes(res)


def test_no_probe_still_catches_a_socket_far_below_the_floor(tmp_path, monkeypatch) -> None:
    root = make_cpu_tree(tmp_path, cur={0: 608213, 5: 4442390})
    res = health.check(sysfs_root=str(root), proc_root=str(root), probe_load=False, hsmp_reader=no_hsmp)
    clamp = [f for f in res.findings if f.code == "CPU-SOCKET-CLOCK-CLAMPED"]
    assert len(clamp) == 1 and clamp[0].evidence["socket"] == 0
    assert "(its busiest CPUs, no probe)" in clamp[0].summary
    assert "under half" not in clamp[0].summary  # that comparison needs the probe



@pytest.mark.parametrize(("family", "model", "release", "old"), [
    (0x1A, 0x02, "6.8.0-149-generic", True),   # EPYC 9555 on Ubuntu 24.04's GA kernel
    (0x1A, 0x02, "6.9.0", False),
    (0x1A, 0x02, "7.0.0-44-generic", False),
    (0x1A, 0x11, "6.8.0-149-generic", False),  # outside models 00h-0Fh: not what 6.9 changed
    (0x19, 0x01, "6.8.0-106-generic", False),  # Milan: 6.8 supports it
    (None, None, "6.8.0", False),
])
def test_kernel_too_old(family, model, release, old) -> None:
    assert hsmp.kernel_too_old(family, model, release) is old


def test_epyc_9005_on_an_old_kernel_says_so(tmp_path, monkeypatch, capsys) -> None:
    root = make_cpu_tree(tmp_path / "sys")
    (tmp_path / "etc").mkdir()
    (root / "cpuinfo").write_text("processor\t: 0\nvendor_id\t: AuthenticAMD\ncpu family\t: 26\nmodel\t\t: 2\n"
                                  "apicid\t\t: 0\n\n")
    monkeypatch.setattr(os, "sched_getaffinity", lambda _pid: set(range(64)))
    monkeypatch.setattr(health, "spin", Spinner(root, {0: 608213, 1: 4442390}))
    monkeypatch.setattr(health.time, "sleep", lambda _s: None)
    monkeypatch.setattr(health.hsmp_mod, "read", no_hsmp)
    monkeypatch.setattr(health, "PROC_ROOT", str(root))
    monkeypatch.setattr(health, "kernel_release", lambda: "6.8.0-149-generic")
    rc = cli.main(["cpu", "--sysfs-root", str(root), "--host-root", str(tmp_path)])
    out = capsys.readouterr().out
    assert rc == EXIT_CRIT
    assert "is older than Linux 6.9" in out and "EPYC 9005" in out
    clamp_action = next(ln for ln in out.splitlines() if ln.strip().startswith("->"))
    assert "modprobe amd_hsmp`;" not in clamp_action and "Linux 6.9 or newer" in clamp_action
    last = out.strip().splitlines()[-1]
    assert "hsmp=no-old-kernel" in last and 'next="sudo provocative bundle"' in last
