"""NVLink check. Every name, serial and count is made up; the line layout is nvidia-smi's."""

from __future__ import annotations

import json
from typing import Dict, List, Optional

import pytest

from conftest import codes, fixture, host_table
from provocative_cli import cli, render
from provocative_cli.gpu import nvlink
from provocative_cli.gpu.smi import Gpu
from provocative_cli.model import EXIT_INCOMPLETE, EXIT_OK, EXIT_USAGE, EXIT_WARN, Severity, Status
from provocative_cli.runner import FakeRunner

STATUS = "nvidia-smi nvlink --status"
COUNTERS = "nvidia-smi nvlink --errorcounters"
NVL5 = {"Tx packets": 1000, "Rx packets": 1000, "Malformed packet Errors": 0, "Rx Errors": 0,
        "Link recovery successful events": 0, "Link recovery failed events": 0,
        "Total link recovery events": 0, "Effective Errors": 0, "Effective BER": "15e-255",
        "Symbol Errors": 0, "FEC Errors - 0": 90000, "FEC Errors - 1": 40, "FEC Errors - 2": 1,
        "Raw BER Lane 0": 520, "Raw Errors Lane 0": 20, "Raw Errors Lane 1": 21, "PLR Xmit Retry Blocks": 0}
NVL4 = {"Replay Errors": 0, "Recovery Errors": 0, "CRC Errors": 0}


def gpus(n=2, name="NVIDIA B200"):
    return [Gpu(index=i, pci=f"0000:{i:02x}:00", bus_id=f"00000000:{i:02X}:00.0", name=name,
                serial=f"165000000000{i}", module_id=i + 1) for i in range(n)]


def status(gs: List[Gpu], links=18, speed="50 GB/s", odd: Optional[Dict] = None) -> str:
    """odd: {(gpu, link): text}; text None leaves the line out."""
    out = ""
    for g in gs:
        out += f"GPU {g.index}: {g.name} (UUID: GPU-11111111-2222-3333-4444-55555555550{g.index})\n"
        for n in range(links):
            text = (odd or {}).get((g.index, n), speed)
            out += "" if text is None else f"\t Link {n}: {text}\n"
    return out


def counters(gs: List[Gpu], links=18, base: Optional[Dict] = None, odd: Optional[Dict] = None) -> str:
    """odd: {(gpu, link): {counter: value}} on top of base."""
    out = ""
    for g in gs:
        out += f"GPU {g.index}: {g.name} (UUID: GPU-11111111-2222-3333-4444-55555555550{g.index})\n"
        for n in range(links):
            for k, v in {**(base or NVL5), **(odd or {}).get((g.index, n), {})}.items():
                out += f"\t Link {n}: {k}: {v}\n"
    return out


def run(gs, st, *reads, sample=None, st2=None, all_links=False, times=(100.0, 110.0)):
    """The check with canned answers; `reads` are the successive --errorcounters outputs."""
    ans = {STATUS: [st, st2 if st2 is not None else st], COUNTERS: list(reads)}
    slept: List[float] = []
    clock = iter(times)

    def answer(argv):
        out = ans[" ".join(argv)].pop(0)
        return out if isinstance(out, tuple) else (0, out)

    r = FakeRunner(table={STATUS: answer, COUNTERS: answer})
    res = nvlink.check(r, gs, sample_s=sample, all_links=all_links, sleep=slept.append, clock=lambda: next(clock))
    assert slept == ([sample] if sample and reads and len(ans[COUNTERS]) < len(reads) - 1 else [])
    return res


def by_code(res):
    return {f.code: f for f in res.findings}


# --- parsing ---------------------------------------------------------------------------------


@pytest.mark.parametrize("text,state,speed", [
    ("53.125 GB/s", "up", 53.125), ("26.562 GB/s", "up", 26.562), ("25 GB/s - Active", "up", 25.0),
    ("<inactive>", "down", None), ("(inactive)", "down", None), ("Inactive", "down", None),
    ("0 GB/s", "down", None), ("Sleep", "sleep", None), ("<sleep>", "sleep", None),
    ("Active Traffic Disabled", "other", None), ("N/A", "other", None), ("", "other", None),
])
def test_link_states(text, state, speed):
    gs = gpus(1)
    ln = nvlink.parse_status(status(gs, 1, text), gs)[0].links[0]
    assert (ln.state, ln.speed) == (state, speed)


def test_counters_keep_only_counts():
    c = nvlink.parse_counters(fixture("nvidia-smi-nvlink-errorcounters.txt"))
    assert sorted(c) == [0, 1] and sorted(c[0]) == [0, 1]
    assert c[0][0]["Raw Errors Lane 0"] == 1200 and c[1][1]["Raw Errors Lane 1"] == 640
    assert not [n for n in c[0][0] if "BER" in n]  # encoded rates, not counts
    c = nvlink.parse_counters("GPU 0: X (UUID: GPU-1)\n\t Link 0: Rx Errors: N/A\n\t Link 0: Tx bytes: 1,234\n"
                              "\t Link 0: <inactive>\nUnable to read\n")
    assert c == {0: {0: {"Tx bytes": 1234}}}


# --- one read --------------------------------------------------------------------------------


def test_healthy_host_has_no_findings():
    gs = gpus(8)
    res = run(gs, status(gs), counters(gs))
    assert res.status == Status.RAN and res.findings == []
    rows, _ = nvlink.gpu_rows(res.data)
    assert len(rows) == 8 and rows[0][3:5] == ["18/18", "50 GB/s"]
    assert nvlink.link_rows(res.data)[0] == []  # no link has anything to report
    res = run(gs, status(gs), counters(gs), all_links=True)
    assert len(nvlink.link_rows(res.data)[0]) == 8 * 18


@pytest.mark.parametrize("odd,down", [({(1, 3): "<inactive>", (1, 7): "<inactive>"}, [3, 7]),
                                      ({(1, 17): None}, [17])])
def test_link_down_on_a_board_with_known_wiring_is_critical(odd, down):
    gs = gpus()
    res = run(gs, status(gs, odd=odd), counters(gs))
    f = by_code(res)["GPU-NVLINK-DOWN"]
    assert f.severity == Severity.CRIT and f.evidence["down"] == down and f.component.startswith("GPU1 SXM2")
    assert f"{18 - len(down)} of 18 NVLinks up" in f.summary and f.evidence["serial"] == "1650000000001"
    assert codes(res.findings) == ["GPU-NVLINK-DOWN"]


def test_all_links_inactive_message_and_a_gpu_that_lists_none():
    gs = gpus()
    st = status(gs[:1]) + "GPU 1: NVIDIA B200 (UUID: GPU-x)\n" \
                          "NVML: Unable to retrieve NVLink information as all links are inActive\n"
    f = by_code(run(gs, st, counters(gs[:1])))["GPU-NVLINK-DOWN"]
    assert f.severity == Severity.CRIT and "0 of 18 NVLinks up (no link is up)" in f.summary
    f = by_code(run(gs, status(gs[:1]), counters(gs[:1])))["GPU-NVLINK-DOWN"]
    assert "lists none for this GPU" in f.summary


@pytest.mark.parametrize("name,links,speed", [("NVIDIA H100 80GB HBM3", 18, "26.562 GB/s"),
                                              ("NVIDIA A100-SXM4-80GB", 12, "25 GB/s"),
                                              ("NVIDIA B300 SXM6 AC", 18, "53.125 GB/s"),
                                              ("Tesla V100-SXM2-32GB", 6, "25.781 GB/s")])
def test_link_counts_per_generation(name, links, speed):
    gs = gpus(name=name)
    assert run(gs, status(gs, links, speed), counters(gs, links, NVL4)).findings == []


def test_bridged_cards_are_compared_with_each_other():
    gs = gpus(name="NVIDIA H100 NVL")
    unused = {(g, n): "<inactive>" for g in (0, 1) for n in (4, 5, 10, 11, 16, 17)}
    res = run(gs, status(gs, 18, "26.562 GB/s", unused), counters(gs, 18, NVL4))
    assert res.findings == [] and nvlink.gpu_rows(res.data)[0][0][3] == "12/12"
    assert nvlink.link_rows(res.data)[0] == []  # links the card never uses are not reported
    res = run(gs, status(gs, 18, "26.562 GB/s", {**unused, (1, 0): "<inactive>"}), counters(gs, 18, NVL4))
    f = by_code(res)["GPU-NVLINK-DOWN"]
    assert f.severity == Severity.WARN and "11 of 12" in f.summary and "another NVIDIA H100 NVL" in f.summary


def test_cards_without_a_bridge_are_fine():
    gs = gpus(name="NVIDIA RTX A6000")
    res = run(gs, status(gs, 4, "<inactive>"), counters(gs, 4, NVL4))
    assert res.status == Status.RAN and res.findings == [] and "without an NVLink bridge" in res.note
    st = "".join(f"GPU {i}: NVIDIA RTX A6000 (UUID: GPU-x)\nNVML: Unable to retrieve NVLink information as all "
                 "links are inActive\n" for i in (0, 1))
    res = run(gs, st, sample=10)  # no counter read, no sample, no complaint
    assert res.status == Status.RAN and res.findings == []


def test_gpus_without_nvlink_are_skipped():
    gs = gpus(name="NVIDIA RTX PRO 6000 Blackwell Server Edition")
    for st in ("", status(gs, 0), status(gs, 0) + "Not supported\n", (2, "", "Not supported")):
        assert run(gs, st).status == Status.SKIPPED
    assert "exit 2" in run(gs, (2, "", "odd failure")).note  # inside doctor: skipped, reason kept


def test_known_board_without_an_answer_is_not_called_healthy():
    gs = gpus()
    res = run(gs, status(gs, 0))
    assert res.status == Status.UNAVAILABLE and "lists no NVLinks" in res.note
    res = run(gs, (2, "Invalid combination of input arguments. Please run 'nvidia-smi -h' for help.\n"))
    assert res.status == Status.UNAVAILABLE and "Invalid combination" in res.note


def test_slow_links():
    gs = gpus()
    res = run(gs, status(gs, odd={(1, 5): "25 GB/s"}), counters(gs))
    f = by_code(res)["GPU-NVLINK-SLOW"]
    assert f.severity == Severity.WARN and "link 5 at 25 GB/s" in f.summary and "GPU1" in f.component
    assert nvlink.gpu_rows(res.data)[0][1][4] == "25-50 GB/s"
    assert nvlink.link_rows(res.data)[0][0][3] == "25 GB/s (slow)"
    # every link equally slow: only NVIDIA's published minimum for the model shows it
    assert codes(run(gs, status(gs, speed="25 GB/s"), counters(gs)).findings) == ["GPU-NVLINK-SLOW"] * 2


def test_asleep_and_unknown_states():
    gs = gpus()
    res = run(gs, status(gs, odd={(0, 1): "Sleep", (1, 2): "Active Traffic Disabled"}), counters(gs))
    f = by_code(res)
    assert set(f) == {"GPU-NVLINK-ASLEEP", "GPU-NVLINK-STATE"}  # neither counts as down
    assert f["GPU-NVLINK-ASLEEP"].severity == Severity.INFO and f["GPU-NVLINK-STATE"].severity == Severity.WARN
    assert nvlink.gpu_rows(res.data)[0][0][3] == "17/18 (1 asleep)"


@pytest.mark.parametrize("base,odd,code,sev,text", [
    (NVL5, {"Link recovery failed events": 1, "Total link recovery events": 1}, "GPU-NVLINK-RECOVERY-FAILED",
     Severity.WARN, "link 5 failed 1"),
    (NVL5, {"Link recovery successful events": 3, "Total link recovery events": 3}, "GPU-NVLINK-RECOVERY",
     Severity.WARN, "link 5 recovered 3"),
    (NVL5, {"Effective Errors": 12, "Rx Errors": 1}, "GPU-NVLINK-ERRORS", Severity.WARN,
     "link 5 Rx Errors 1 + Effective Errors 12"),
    (NVL5, {"PLR Xmit Retry Blocks": 9}, "GPU-NVLINK-RESENT", Severity.INFO, "PLR Xmit Retry Blocks 9"),
    (NVL4, {"Recovery Errors": 2}, "GPU-NVLINK-RECOVERY", Severity.WARN, "link 5 recovered 2"),
    (NVL4, {"CRC Errors": 4, "Replay Errors": 4}, "GPU-NVLINK-RESENT", Severity.INFO, "CRC Errors 4"),
])
def test_counters_above_zero(base, odd, code, sev, text):
    gs = gpus()
    res = run(gs, status(gs), counters(gs, 18, base, {(1, 5): odd}))
    assert codes(res.findings) == [code]
    assert res.findings[0].severity == sev and text in res.findings[0].summary
    assert nvlink.gpu_rows(res.data)[0][1][6].startswith("link 5: ")
    assert [r[2] for r in nvlink.link_rows(res.data)[0]] == ["5"]


def test_corrected_errors_are_never_more_than_info():
    gs = gpus(8)
    res = run(gs, status(gs), counters(gs, odd={(0, 0): {"Raw Errors Lane 0": 170000000}}))
    assert codes(res.findings) == ["GPU-NVLINK-CORRECTED-TOTAL"]
    f = res.findings[0]
    assert f.severity == Severity.INFO and nvlink.NO_LIMIT in f.summary
    assert "GPU0 SXM1 link 0 lane 0: 170,000,000" in f.summary and "--sample 60" in f.summary


def test_the_busiest_lane_of_an_ordinary_host_is_not_singled_out():
    # A wide spread is normal: here the highest lane is 200 times the median.
    gs = gpus(8)
    odd = {(g, n): {"Raw Errors Lane 0": 7000 * (n + 1) ** 2 * (g + 1), "Raw Errors Lane 1": 30000}
           for g in range(8) for n in range(18)}
    assert run(gs, status(gs), counters(gs, odd=odd)).findings == []


def test_old_driver_without_counters():
    gs = gpus()
    bad = (2, "", "Invalid combination of input arguments. Please run 'nvidia-smi -h' for help.")
    res = run(gs, status(gs), bad)
    assert res.status == Status.RAN and codes(res.findings) == ["GPU-NVLINK-NO-COUNTERS"]
    res = run(gs, status(gs), bad, sample=10)
    assert res.status == Status.UNAVAILABLE and res.note.startswith("no sample: ")
    assert res.data["gpus"][0]["links_up"] == 18  # the state is still there and still shown
    assert any("18/18" in line for line in render.nvlink_tables(res))


# --- two reads -------------------------------------------------------------------------------


def test_sample_reports_rates_per_lane():
    gs = gpus(8)
    a = counters(gs, odd={(0, 0): {"Raw Errors Lane 0": 5000}})
    b = counters(gs, odd={(0, 0): {"Raw Errors Lane 0": 12000}, (3, 2): {"Raw Errors Lane 1": 41}})
    res = run(gs, status(gs), a, b, sample=10)
    assert codes(res.findings) == ["GPU-NVLINK-CORRECTED-RATE"]
    f = res.findings[0]
    assert f.severity == Severity.INFO and nvlink.NO_LIMIT in f.summary
    assert "highest GPU0 SXM1 link 0 lane 0 at 700/s; next highest 2.0/s, median 0/s over the 288 lanes" in f.summary
    assert "Far above the other lanes: GPU0 SXM1 link 0 lane 0." in f.summary
    ln = res.data["gpus"][0]["links"][0]
    assert ln["corrected_per_second"] == {"lane 0": 700.0, "lane 1": 0.0}
    assert res.data["sample_seconds"] == 10.0 and "10 s apart" in res.note
    rows, header = nvlink.link_rows(res.data)
    assert header[-1] == "CORRECTED NOW" and rows[0][-1] == "lane 0: 700/s, lane 1: 0/s"
    quiet = run(gs, status(gs), a, a, sample=10).findings
    assert "no corrected raw errors during the 10 s sample" in quiet[0].summary


def test_fec_bins_stand_in_where_lanes_are_not_reported():
    gs = gpus(8)
    base = {k: v for k, v in NVL5.items() if not k.startswith("Raw")}
    res = run(gs, status(gs), counters(gs, base=base),
              counters(gs, base={**base, "FEC Errors - 0": 990000}, odd={(2, 4): {"FEC Errors - 1": 540}}), sample=10)
    f = by_code(res)["GPU-NVLINK-CORRECTED-RATE"]
    assert "highest GPU2 SXM3 link 4 at 50/s" in f.summary and "144 links" in f.summary  # bin 0 is no error


@pytest.mark.parametrize("base,name,sev", [
    (NVL5, "Effective Errors", Severity.WARN), (NVL5, "Link recovery successful events", Severity.WARN),
    (NVL5, "Link recovery failed events", Severity.CRIT), (NVL4, "CRC Errors", Severity.WARN),
    (NVL4, "Replay Errors", Severity.WARN), (NVL4, "Recovery Errors", Severity.WARN),
])
def test_error_counters_that_climb(base, name, sev):
    gs = gpus()
    res = run(gs, status(gs), counters(gs, base=base, odd={(1, 3): {name: 5}}),
              counters(gs, base=base, odd={(1, 3): {name: 25}}), sample=10)
    f = by_code(res)["GPU-NVLINK-CLIMBING"]
    assert f.severity == sev and f"link 3 {name} +20 (2.0/s)" in f.summary
    assert f.evidence["rose"] == {3: {name: 20}}


def test_counters_reset_between_the_reads():
    gs = gpus()
    a = counters(gs, odd={(1, 3): {"Link recovery failed events": 2, "Raw Errors Lane 0": 9000}})
    b = counters(gs, odd={(1, n): {"Tx packets": 5, "Raw Errors Lane 0": 0} for n in range(18)})
    res = run(gs, status(gs), a, b, sample=10)
    f = by_code(res)
    assert "went backwards" in f["GPU-NVLINK-COUNTER-RESET"].summary
    assert "GPU1" in f["GPU-NVLINK-COUNTER-RESET"].component
    assert "failed 2" in f["GPU-NVLINK-RECOVERY-FAILED"].summary  # what the reset wiped is not lost
    assert "GPU-NVLINK-CLIMBING" not in f
    assert "36 of this host's 72 lanes (no rate" in f["GPU-NVLINK-CORRECTED-RATE"].summary  # GPU0 only


@pytest.mark.parametrize("name,value,limit", [("Link recovery successful events", 255, True),
                                              ("Symbol Errors", 65535, True), ("Rx Errors", 254, False),
                                              ("Raw Errors Lane 0", 2 ** 32 - 1, True),
                                              ("Raw Errors Lane 0", 255, False)])
def test_counters_at_their_limit(name, value, limit):
    gs = gpus()
    c = counters(gs, odd={(0, 2): {name: value}})
    res = run(gs, status(gs), c, c, sample=10)
    assert ("GPU-NVLINK-COUNTER-LIMIT" in by_code(res)) is limit
    if limit:
        ln = res.data["gpus"][0]["links"][0]
        assert ln["at_limit"] == [name] and name not in ln["per_second"]


def test_second_read_fails():
    gs = gpus()
    res = run(gs, status(gs), counters(gs), (None, ""), sample=10)
    assert res.status == Status.UNAVAILABLE and "no sample" in res.note and res.findings == []
    res = run(gs, status(gs), counters(gs), counters(gs), sample=10, st2=(255, "", "driver busy"))
    assert res.status == Status.RAN and "GPU-NVLINK-DOWN" not in by_code(res)
    assert "driver busy" in res.data["errors"][0]


def test_link_that_drops_during_the_sample():
    gs = gpus()
    res = run(gs, status(gs), counters(gs), counters(gs), sample=10, st2=status(gs, odd={(0, 4): "<inactive>"}))
    f = by_code(res)
    assert f["GPU-NVLINK-DOWN"].severity == Severity.CRIT
    assert "link 4 50 GB/s -> inactive" in f["GPU-NVLINK-STATE"].summary


# --- command line -----------------------------------------------------------------------------


def cmd(capsys, tmp_path, argv, table=None, missing=("dmesg",)):
    empty = tmp_path / "nosys"
    empty.mkdir(exist_ok=True)
    r = FakeRunner(table=host_table(table), missing=missing)
    rc = cli.main(argv + ["--sysfs-root", str(empty)], runner=r)
    out = capsys.readouterr()
    return rc, out.out, out.err, [" ".join(c.argv) for c in r.log]


def test_cli_text_and_json(capsys, tmp_path):
    rc, out, _, ran = cmd(capsys, tmp_path, ["gpu", "nvlink"])
    assert rc == EXIT_OK and out.splitlines()[-1] == "RESULT: OK exit=0 crit=0 warn=0 info=0"
    assert "[nvlink] ran" in out and "18/18" in out and "Completed" in out and "[gpu]" not in out
    assert [c for c in ran if " nvlink " in c] == [STATUS, COUNTERS]  # one read each, and only reads
    rc, out, _, _ = cmd(capsys, tmp_path, ["gpu", "nvlink", "--all", "--json"])
    d = json.loads(out)
    assert [c["name"] for c in d["checks"]] == ["nvlink"]
    assert [len(g["links"]) for g in d["checks"][0]["data"]["gpus"]] == [18, 18]
    assert d["checks"][0]["data"]["gpus"][0]["links"][0]["counters"]["Raw Errors Lane 0"] == 1200


def test_cli_sample(capsys, tmp_path, monkeypatch):
    slept = []
    monkeypatch.setattr(nvlink.check, "__defaults__", (None, None, False, slept.append, iter([0.0, 5.0]).__next__))
    rc, out, err, ran = cmd(capsys, tmp_path, ["gpu", "nvlink", "--sample", "5"])
    assert rc == EXIT_OK and slept == [5.0] and "again in 5 seconds" in err
    assert [c for c in ran if " nvlink " in c] == [STATUS, COUNTERS, COUNTERS, STATUS]
    assert "GPU-NVLINK-CORRECTED-RATE" in out and out.splitlines()[-1].startswith("RESULT: INFO exit=0")


@pytest.mark.parametrize("value", ["0", "301", "-5", "nan", "inf", "1m"])
def test_cli_sample_range(capsys, value):
    with pytest.raises(SystemExit) as exc:
        cli.main(["gpu", "nvlink", f"--sample={value}"], runner=FakeRunner())
    assert exc.value.code == EXIT_USAGE and "from 1 to 300" in capsys.readouterr().err


def test_cli_without_nvidia_smi(capsys, tmp_path):
    rc, out, _, _ = cmd(capsys, tmp_path, ["gpu", "nvlink"], missing=("nvidia-smi", "dmesg"))
    assert "GPU-NO-DRIVER" in out and "exit=3" in out
    rc, out, _, _ = cmd(capsys, tmp_path, ["doctor"], missing=("nvidia-smi", "dmesg"))
    assert out.count("[GPU-NO-DRIVER]") == 1 and "[nvlink] skipped" in out  # reported once
    rc, out, _, _ = cmd(capsys, tmp_path, ["gpu", "nvlink"], {"lspci -n -d 10de:": (0, "")}, ("nvidia-smi",))
    assert rc == EXIT_OK and "[nvlink] skipped - no NVIDIA GPUs" in out


def test_cli_failed_command_is_exit_4(capsys, tmp_path):
    rc, out, _, _ = cmd(capsys, tmp_path, ["gpu", "nvlink"], {STATUS: (2, "", "unknown option")})
    assert rc == EXIT_INCOMPLETE and "unknown option" in out and out.splitlines()[-1].startswith("RESULT: OK exit=4")


def test_doctor_includes_nvlink_without_sampling(capsys, tmp_path):
    rc, out, _, ran = cmd(capsys, tmp_path, ["doctor"])
    assert "[nvlink] ran" in out and ran.count(COUNTERS) == 1 and ran.count(STATUS) == 1
    assert ran.count("nvidia-smi -q") == 1  # the GPU list is shared with the gpu check
    for argv in (["doctor", "--skip-gpu"], ["gpu"], ["gpu", "xid"], ["ib"], ["cpu", "--no-probe"]):
        assert not [c for c in cmd(capsys, tmp_path, argv)[3] if "nvlink" in c], argv


def test_fabric_state_is_reported_once(capsys, tmp_path):
    q = {"nvidia-smi -q": (0, fixture("nvidia-smi-q.txt").replace(": Completed", ": In Progress"))}
    rc, out, _, _ = cmd(capsys, tmp_path, ["gpu", "nvlink"], q)
    assert rc == EXIT_WARN and out.count("[GPU-FABRIC-NOT-READY]") == 2 and "In Progress" in out
    _, out, _, _ = cmd(capsys, tmp_path, ["doctor"], q)
    assert out.count("[GPU-FABRIC-NOT-READY]") == 2
