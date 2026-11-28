from __future__ import annotations

import datetime as dt

from conftest import LSPCI_TWO_GPUS, codes, fixture, host_table
from provocative_cli import logs
from provocative_cli.gpu import health, xid
from provocative_cli.gpu.smi import Gpu
from provocative_cli.gpu.xid_catalog import XID
from provocative_cli.model import Severity, Status
from provocative_cli.runner import FakeRunner

NOW = dt.datetime(2026, 11, 27, 12, 0, tzinfo=dt.timezone.utc)


def _klog(days=30):
    r = FakeRunner(table={"journalctl _TRANSPORT=kernel*": (0, fixture("journal-kernel.txt"))})
    return logs.read_kernel_log(r, dt.timedelta(days=days), now=NOW)


def test_catalog_has_the_memory_error_xids():
    for code in (48, 63, 64, 79, 94, 95, 154, 171):
        assert code in XID
    assert XID[64][3] == "CONTACT_SUPPORT"


def test_xid_parse_maps_gpu_and_redacts_process_names():
    gpus = [Gpu(index=7, pci="0000:f4:00", bus_id="00000000:F4:00.0", serial="1650000000008", module_id=8)]
    events = xid.parse(_klog().lines, gpus)
    assert [e.xid for e in events] == [48, 171, 63, 94, 154, 48, 63]
    e = events[0]
    assert (e.gpu_index, e.module_id, e.gpu_serial, e.pid) == (7, 8, "1650000000008", "31337")
    assert "train.py" not in e.message and e.message.startswith("An uncorrectable double bit error")
    assert "train.py" in xid.parse(_klog().lines, gpus, keep_process_names=True)[0].message
    rows = {r["xid"]: r for r in xid.summarize(events)}
    assert rows[48]["count"] == 2
    assert rows[48]["first"] == "2026-11-18T09:12:50Z" and rows[48]["last"] == "2026-11-27T08:43:03Z"


def test_gpu_check_flags_the_bad_gpu_only():
    r = FakeRunner(table=host_table())
    res = health.check(r, _klog())
    assert res.status == Status.RAN
    by_code = {f.code: f for f in res.findings}
    assert by_code["GPU-ROW-REMAP-PENDING"].severity == Severity.WARN
    assert by_code["GPU-RECOVERY-ACTION"].severity == Severity.CRIT
    assert "Drain and Reset" in by_code["GPU-RECOVERY-ACTION"].summary
    assert by_code["GPU-XID-48"].severity == Severity.WARN
    assert "recurring on 2 different days" in by_code["GPU-XID-48"].summary
    assert "contact support" in by_code["GPU-XID-48"].action.lower()
    assert by_code["GPU-ECC-UE-LIFETIME"].severity == Severity.INFO
    assert "GPU-ROW-REMAP-FAILED" not in by_code
    # every GPU-level finding is about GPU1/SXM8, none about the healthy GPU0
    assert all("SXM8" in f.component for f in res.findings if f.code.startswith("GPU-") and
               f.code not in ("GPU-NO-KERNEL-LOG",))
    assert res.data["gpus"][1]["serial"] == "1650000000008"


def test_gpu_check_single_xid48_is_not_called_recurring():
    res = health.check(FakeRunner(table=host_table()), _klog(days=3))
    f = {f.code: f for f in res.findings}["GPU-XID-48"]
    assert "recurring" not in f.summary


def test_remap_failure_and_fallen_off_bus_are_critical():
    t = host_table({
        "nvidia-smi --query-remapped-rows=*": (0, "00000000:1B:00.0, 0, 0, No, No\n00000000:F4:00.0, 0, 9, No, Yes\n"),
        "journalctl _TRANSPORT=kernel*": (0, "2026-11-27T10:00:00+0000 h kernel: NVRM: Xid (PCI:0000:1b:00): 79, "
                                             "pid='<unknown>', name=<unknown>, GPU has fallen off the bus.\n"),
    })
    r = FakeRunner(table=t)
    klog = logs.read_kernel_log(r, dt.timedelta(days=1), now=NOW)
    res = health.check(r, klog)
    sev = {f.code: f.severity for f in res.findings}
    assert sev["GPU-ROW-REMAP-FAILED"] == Severity.CRIT
    assert sev["GPU-XID-79"] == Severity.CRIT


def test_missing_gpu_detected_from_pci_count():
    t = host_table({"lspci -n -d 10de:": (0, LSPCI_TWO_GPUS + "2a:00.0 0302: 10de:2901 (rev a1)\n")})
    res = health.check(FakeRunner(table=t), None)
    assert "GPU-MISSING" in codes(res.findings)


def test_no_driver_but_gpus_present():
    r = FakeRunner(table={"lspci -n -d 10de:": (0, LSPCI_TWO_GPUS)}, missing=("nvidia-smi",))
    res = health.check(r, None)
    assert res.status == Status.UNAVAILABLE and codes(res.findings) == ["GPU-NO-DRIVER"]


def test_no_gpus_at_all_is_skipped():
    r = FakeRunner(table={"lspci -n -d 10de:": (0, "")}, missing=("nvidia-smi",))
    assert health.check(r, None).status == Status.SKIPPED


def test_healthy_host_has_no_warnings():
    t = host_table({
        "nvidia-smi --query-gpu=*": (0, fixture("nvidia-smi-query-gpu.csv").splitlines()[0] + "\n"),
        "nvidia-smi --query-remapped-rows=*": (0, "00000000:1B:00.0, 0, 0, No, No\n"),
        "lspci -n -d 10de:": (0, "1b:00.0 0302: 10de:2901 (rev a1)\n"),
        "journalctl _TRANSPORT=kernel*": (0, ""),
    })
    r = FakeRunner(table=t, missing=("dmesg",))
    klog = logs.read_kernel_log(r, dt.timedelta(days=1), now=NOW, kern_log_paths=[])
    res = health.check(r, klog)
    assert max((f.severity for f in res.findings), default=Severity.OK) <= Severity.INFO


def test_xid154_summary_names_the_requested_action():
    res = health.check(FakeRunner(table=host_table()), _klog())
    f = {f.code: f for f in res.findings}["GPU-XID-154"]
    assert "to 0x4 (Drain and Reset)" in f.summary


def test_driver_mismatch_in_log_is_reported():
    t = host_table({"journalctl _TRANSPORT=kernel*": (0, (
        "2026-11-20T10:00:00+0000 h kernel: NVRM: API mismatch: the client 'nvidia-smi' (pid 1)\n"
        "2026-11-20T10:00:01+0000 h kernel: NVRM: API mismatch: the client 'nvidia-smi' (pid 2)\n"))})
    r = FakeRunner(table=t)
    res = health.check(r, logs.read_kernel_log(r, dt.timedelta(days=30), now=NOW))
    f = {f.code: f for f in res.findings}["GPU-DRIVER-MISMATCH-LOGGED"]
    assert f.severity == Severity.INFO and f.evidence["count"] == 2


def test_geforce_serial_zero_is_not_a_serial():
    t = host_table({"nvidia-smi --query-gpu=*": (0, fixture("nvidia-smi-query-gpu.csv").replace("1650000000001", "0"))})
    res = health.check(FakeRunner(table=t), None)
    assert res.data["gpus"][0]["serial"] is None


def test_xids_before_the_last_boot_are_marked_and_154_is_satisfied():
    res = health.check(FakeRunner(table=host_table()), _klog(), boot_iso="2026-11-20T00:00:00Z")
    f = {x.code: x for x in res.findings}
    assert f["GPU-XID-154"].severity == Severity.INFO  # 11-18 reboot request, host booted 11-20
    assert "before the last reboot" in f["GPU-XID-154"].summary
    assert f["GPU-XID-48"].severity == Severity.WARN  # the 11-27 occurrence is after the boot
    assert "before the last reboot" not in f["GPU-XID-48"].summary
    res = health.check(FakeRunner(table=host_table()), _klog(), boot_iso="2026-11-10T00:00:00Z")
    assert {x.code: x for x in res.findings}["GPU-XID-154"].severity == Severity.WARN
