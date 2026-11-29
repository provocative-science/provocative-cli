from __future__ import annotations

import datetime as dt

import pytest

from conftest import fixture
from provocative_cli import logs
from provocative_cli.gpu import smi
from provocative_cli.runner import FakeRunner

UTC = dt.timezone.utc
NOW = dt.datetime(2026, 11, 27, 12, 0, tzinfo=UTC)


@pytest.mark.parametrize("text,seconds", [("30m", 1800), ("24h", 86400), ("7d", 604800), ("2w", 1209600)])
def test_parse_duration(text, seconds):
    assert logs.parse_duration(text).total_seconds() == seconds


@pytest.mark.parametrize("bad", ["", "7", "seven days", "7y", "-1d"])
def test_parse_duration_rejects(bad):
    with pytest.raises(ValueError):
        logs.parse_duration(bad)


@pytest.mark.parametrize(
    "line,expected",
    [
        ("2026-11-27T08:43:03.123456+0000 host kernel: x", dt.datetime(2026, 11, 27, 8, 43, 3, 123456, UTC)),
        ("2026-11-27T03:43:03,5-05:00 x", dt.datetime(2026, 11, 27, 8, 43, 3, 500000, UTC)),
        ("2026-11-27T08:43:03Z x", dt.datetime(2026, 11, 27, 8, 43, 3, tzinfo=UTC)),
    ],
)
def test_parse_timestamp_iso(line, expected):
    ts, rest = logs.parse_timestamp(line)
    assert ts == expected
    assert rest.endswith("x")


def test_parse_timestamp_syslog_year_rollover():
    ts, _ = logs.parse_timestamp("Dec 31 23:00:00 host kernel: x", now=dt.datetime(2027, 1, 1, 1, tzinfo=UTC))
    assert ts is not None and ts.year == 2026


def test_read_kernel_log_journalctl_filters_window():
    r = FakeRunner(table={"journalctl _TRANSPORT=kernel*": (0, fixture("journal-kernel.txt"))})
    klog = logs.read_kernel_log(r, dt.timedelta(days=3), now=NOW)
    assert klog.source == "journalctl"
    assert all(ln.ts >= NOW - dt.timedelta(days=3) for ln in klog.lines)
    assert len(klog.lines) == 4  # 11-25 link down/up + 11-27 two Xids


def test_read_kernel_log_falls_back_to_dmesg_then_files(tmp_path):
    r = FakeRunner(table={"dmesg --time-format iso": (0, "2026-11-27T11:00:00,000000+00:00 NVRM: hi\n")},
                   missing=("journalctl",))
    klog = logs.read_kernel_log(r, dt.timedelta(days=1), now=NOW)
    assert klog.source == "dmesg" and klog.lines[0].text == "NVRM: hi"

    f = tmp_path / "kern.log"
    f.write_text("2026-11-27T11:00:00.000000+00:00 host kernel: mlx5_core: x\n")
    r = FakeRunner(missing=("journalctl", "dmesg"))
    klog = logs.read_kernel_log(r, dt.timedelta(days=1), now=NOW, kern_log_paths=[str(f)])
    assert klog.source == "kern.log" and len(klog.lines) == 1

    klog = logs.read_kernel_log(r, dt.timedelta(days=1), now=NOW, kern_log_paths=[str(tmp_path / "nope")])
    assert klog.source == "none" and klog.lines == []


def test_relevant_lines_drops_unrelated():
    r = FakeRunner(table={"journalctl _TRANSPORT=kernel*": (0, fixture("journal-kernel.txt"))})
    klog = logs.read_kernel_log(r, dt.timedelta(days=30), now=NOW)
    texts = [ln.text for ln in logs.relevant_lines(klog)]
    assert not any("usb" in t for t in texts)
    assert any("Xid" in t for t in texts)


@pytest.mark.parametrize("bus,expected", [
    ("00000000:F4:00.0", "0000:f4:00"), ("0000:f4:00", "0000:f4:00"), ("PCI:0000:f4:00", "0000:f4:00"),
    ("f4:00.0", "0000:f4:00"),
])
def test_norm_pci(bus, expected):
    assert smi.norm_pci(bus) == expected


def test_parse_q_tree_and_duplicates():
    tree = smi.parse_q("Attached GPUs : 1\nGPU 00000000:01:00.0\n    A : 1\n    A : 2\n    S\n        B : x\n")
    g = tree["GPU 00000000:01:00.0"]
    assert g["A"] == ["1", "2"] and g["S"]["B"] == "x"


def test_strip_processes_removes_names():
    out = smi.strip_processes(fixture("nvidia-smi-q.txt"))
    assert "secret-customer-model" not in out
    assert "omitted by provocative-cli" in out
    assert "Temperature" in out  # sections after Processes survive
    assert "Processes                             : None" in out


def test_collect_merges_csv_and_q():
    r = FakeRunner(table={
        "nvidia-smi --query-gpu=*": (0, fixture("nvidia-smi-query-gpu.csv")),
        "nvidia-smi --query-remapped-rows=*": (0, fixture("nvidia-smi-remapped-rows.csv")),
        "nvidia-smi -q": (0, fixture("nvidia-smi-q.txt")),
    })
    res = smi.collect(r)
    assert res.errors == [] and res.driver == "570.172.08"
    g0, g1 = res.gpus
    assert (g0.module_id, g1.module_id) == (1, 8)
    assert g1.serial == "1650000000008" and g1.pci == "0000:f4:00"
    assert g1.remap_pending is True and g1.remap_failure is False and g1.remap_uncorrectable == 2
    assert g1.bank_histogram == {"max": 3966, "high": 2, "partial": 0, "low": 0, "none": 0}
    assert g1.dram_uncorrectable_aggregate == 3 and g1.ecc_corrected_aggregate == 677
    assert g1.recovery_action == "Drain and Reset" and g0.recovery_action is None
    assert g1.fabric_state == "Completed"
    assert "secret-customer-model" not in res.raw_q


def test_collect_tolerates_missing_extras():
    r = FakeRunner(table={
        "nvidia-smi --query-gpu=*": (0, fixture("nvidia-smi-query-gpu.csv").replace("1650000000001", "[N/A]")),
        "nvidia-smi --query-remapped-rows=*": (9, "", "Field remapped_rows.pending is not supported"),
        "nvidia-smi -q": (0, "Driver Version : 1\n"),
    })
    res = smi.collect(r)
    assert res.gpus[0].serial is None and res.gpus[1].remap_pending is None
    assert any("remapped-rows" in e for e in res.errors)


def test_collect_reports_failure():
    res = smi.collect(FakeRunner(table={"nvidia-smi --query-gpu=*": (9, "", "NVIDIA-SMI has failed")}))
    assert res.gpus == [] and "NVIDIA-SMI has failed" in res.errors[0]


def test_runner_finds_host_tools_through_symlinks_and_prefers_image(tmp_path):
    import os

    from provocative_cli.runner import Runner

    host = tmp_path / "host"
    (host / "usr/bin").mkdir(parents=True)
    (host / "opt/x").mkdir(parents=True)
    real = host / "opt/x/nvidia-smi.real"
    real.write_text("#!/bin/sh\n")
    real.chmod(0o755)
    os.symlink("/opt/x/nvidia-smi.real", host / "usr/bin/nvidia-smi")  # absolute, host-relative
    r = Runner(host_root=str(host))
    assert r.resolve("nvidia-smi") == ("/usr/bin/nvidia-smi", True)
    assert r.resolve("sh")[1] is False  # the image's own tool wins by default
    assert Runner(host_root=str(host), prefer_host=True).resolve("nvidia-smi")[1] is True
    assert Runner().resolve("nvidia-smi-does-not-exist") is None
    assert r.host_path("/var/log/kern.log") == str(host / "var/log/kern.log")


def test_dmi_placeholders_are_not_serials(tmp_path):
    from provocative_cli import hostinfo

    d = tmp_path / "sys/class/dmi/id"
    d.mkdir(parents=True)
    (d / "product_serial").write_text("To Be Filled By O.E.M.\n")
    (d / "sys_vendor").write_text("Supermicro\n")
    (d / "board_serial").write_text("Default string\n")
    info = hostinfo.collect(str(tmp_path))
    assert info["dmi"].get("sys_vendor") == "Supermicro"
    assert "product_serial" not in info["dmi"] and "board_serial" not in info["dmi"]


BOOTS = """IDX BOOT ID                          FIRST ENTRY                 LAST ENTRY
 -1 5588c8f6f283451f843676627ece86ab Fri 2026-11-12 12:59:30 UTC Fri 2026-11-13 14:25:46 UTC
  0 3154e749ec224db4a1b35c97daac58dc Fri 2026-11-13 14:29:55 UTC Fri 2026-11-27 12:00:00 UTC
"""


def test_journal_first_entry_is_the_oldest_boot_start():
    r = FakeRunner(table={"journalctl --utc --list-boots --no-pager": (0, BOOTS)})
    assert logs.journal_first_entry(r) == dt.datetime(2026, 11, 12, 12, 59, 30, tzinfo=dt.timezone.utc)
    assert logs.journal_first_entry(FakeRunner(table={})) is None


def test_kernel_log_coverage_complete_or_late():
    table = {"journalctl _TRANSPORT=kernel*": (0, fixture("journal-kernel.txt")),
             "journalctl --utc --list-boots --no-pager": (0, BOOTS)}
    reaches = logs.read_kernel_log(FakeRunner(table=table), dt.timedelta(days=3), now=NOW)
    assert reaches.coverage() == "complete"
    late = logs.read_kernel_log(FakeRunner(table=table), dt.timedelta(days=30), now=NOW)
    assert late.coverage() == "starts-late"
    assert "the journal starts at 2026-11-12T12:59:30Z, after the window start" in late.coverage_text()
    no_boots = logs.read_kernel_log(FakeRunner(table={"journalctl _TRANSPORT=kernel*": table[
        "journalctl _TRANSPORT=kernel*"]}), dt.timedelta(days=3), now=NOW)
    assert no_boots.coverage() == "unknown"


def test_bundle_marks_a_late_journal_partial():
    from provocative_cli import bundle
    from provocative_cli.capture import CAPTURED, PARTIAL, Ledger
    from provocative_cli.model import Report

    table = {"journalctl _TRANSPORT=kernel*": (0, fixture("journal-kernel.txt")),
             "journalctl --utc --list-boots --no-pager": (0, BOOTS)}
    for days, status in ((3, CAPTURED), (30, PARTIAL)):
        rep = Report(tool_version="t", collected_at="t", host={})
        rep.kernel_log = logs.read_kernel_log(FakeRunner(table=table), dt.timedelta(days=days), now=NOW)
        ledger = Ledger()
        bundle._log_derived(ledger, rep, full_kernel_log=True, keep_process_names=False)
        entry = ledger.entries[-1]
        assert entry.file == "logs/kernel.txt" and entry.status == status, days
        text = ledger.files["logs/kernel.txt"].decode()
        assert "# coverage: " in text
        if status == PARTIAL:
            assert "rotated out" in entry.reason
