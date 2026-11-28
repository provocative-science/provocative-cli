from __future__ import annotations

import datetime as dt
import io

import pytest

from conftest import codes, fixture, host_table, make_port
from provocative_cli import logs
from provocative_cli.ib import health, parse, peer, sysfs, watch
from provocative_cli.model import Severity, Status
from provocative_cli.runner import FakeRunner

NOW = dt.datetime(2026, 11, 27, 12, 0, tzinfo=dt.timezone.utc)


def test_discover_reads_sysfs(sysroot):
    ports = {p.ca: p for p in sysfs.discover(str(sysroot))}
    p = ports["mlx5_7"]
    assert p.port_guid == "0x0002c90300a0117c" and p.node_guid == "0x0002c90300a0117c"
    assert p.pci == "0000:f5:00.0" and p.netdevs == ["ibp245s0"]
    assert (p.state, p.phys_state, p.rate) == ("ACTIVE", "LinkUp", "400 Gb/sec (4X NDR)")
    assert p.counters["link_downed"] == 255 and p.lid == 0x1A
    assert not ports["mlx5_bond_0"].is_ib


@pytest.mark.parametrize("sel", ["mlx5_7", "mlx5_7/1", "ibp245s0", "0000:f5:00.0",
                                 "0x0002c90300a0117c", "0002:c903:00a0:117c", "2c90300a0117c"])
def test_find_by_any_identifier(sysroot, sel):
    found = sysfs.find(sysfs.discover(str(sysroot)), sel)
    assert [p.ca for p in found] == ["mlx5_7"]


def test_norm_guid_rejects_garbage():
    with pytest.raises(ValueError):
        sysfs.norm_guid("not-a-guid")


def test_mlxlink_parse_and_lanes():
    ml = parse.parse_mlxlink(fixture("mlxlink-peer-marginal.txt"))
    assert ml.get("State") == "Active"
    assert ml.get("Recommendation").startswith("Bad signal integrity")
    assert ml.int("Link Down Counter") == 41
    rx, rng = ml.lanes("Rx Power Current [dBm]")
    assert rx == [-2.1, -2.21, -4.4, -2.7] and rng == (-5.003, 5.0)
    assert ml.get("Group Opcode") is None  # N/A -> None
    assert "Module Info" in ml.sections


@pytest.mark.parametrize("port,devid,arg,label", [
    (21, 0xD2F2, "11", "cage 11 receptacle 1"),
    (22, 0xD2F2, "11/2", "cage 11 receptacle 2"),
    (22, 0xCF08, "22", "port 22"),
    (5, None, "5", "port 5"),
])
def test_switch_port_numbering(port, devid, arg, label):
    assert parse.mlxlink_port_arg(port, devid) == arg
    assert parse.cage_label(port, devid) == label


def test_peer_probe_finds_switch_port_and_counters():
    r = FakeRunner(table=host_table())
    pr = peer.probe(r, "mlx5_7", 1)
    assert (pr.node_type, pr.devid, pr.port, pr.lid) == ("Switch", 0xD2F2, 22, 2)
    assert pr.node_desc == "Quantum-2 Mellanox Technologies"
    assert pr.counters["LinkDownedCounter"] == 255 and pr.counters["SymbolErrorCounter"] == 17
    assert pr.mlxlink_cmd == "mlxlink -d lid-2,mlx5_7,1 -p 11/2 -m -e -c"
    assert "cage 11 receptacle 2" in pr.location


def test_peer_probe_without_tools():
    pr = peer.probe(FakeRunner(missing=("smpquery",)), "mlx5_7", 1)
    assert pr.port is None and "smpquery not installed" in pr.errors[0]


def test_ib_check_on_flapping_rail(sysroot):
    r = FakeRunner(table=host_table())
    klog = logs.read_kernel_log(r, dt.timedelta(days=30), now=NOW)
    res = health.check(r, klog, sysfs_root=str(sysroot))
    assert res.status == Status.RAN
    flapping = [f for f in res.findings if f.evidence.get("ca") == "mlx5_7"]
    c = {f.code: f for f in flapping}
    assert c["IB-LINK-DOWNED"].severity == Severity.WARN
    assert "saturates at 255" in c["IB-LINK-DOWNED"].summary
    assert c["IB-PEER-LINK-DOWNED-COUNTER"].severity == Severity.WARN
    assert "cage 11 receptacle 2" in c["IB-PEER-LINK-DOWNED-COUNTER"].summary
    assert c["IB-PEER-MLXLINK-RECOMMENDATION"].severity == Severity.WARN
    assert c["IB-PEER-RX-POWER-MARGINAL"].severity == Severity.WARN
    assert c["IB-PEER-EFFECTIVE-ERRORS"].severity == Severity.WARN
    assert c["IB-KERNEL-LINK-EVENTS"].evidence["last"] == "2026-11-25T17:58:59Z"
    # the healthy rail produces nothing above INFO, and the Ethernet port is not checked as IB
    healthy = [f for f in res.findings if f.evidence.get("ca") == "mlx5_0"]
    assert all(f.severity <= Severity.INFO for f in healthy)
    assert {p["ca"] for p in res.data["ports"]} == {"mlx5_0", "mlx5_7"}


def test_ib_check_down_port_and_degraded(tmp_path):
    root = tmp_path / "sys"
    make_port(root, "mlx5_0", "0000:1c:00.0", "ibp28s0", "0x0002c90300a00001")
    make_port(root, "mlx5_1", "0000:2c:00.0", "ibp44s0", "0x0002c90300a00002")
    make_port(root, "mlx5_2", "0000:3c:00.0", "ibp60s0", "0x0002c90300a00003", rate="200 Gb/sec (2X NDR)")
    make_port(root, "mlx5_3", "0000:4c:00.0", "ibp76s0", "0x0002c90300a00004",
              state="1: DOWN", phys="2: Polling", rate="10 Gb/sec (4X SDR)")
    res = health.check(FakeRunner(), None, with_peer=False, with_mlxlink=False, sysfs_root=str(root))
    by = {(f.code, f.evidence["ca"]): f for f in res.findings}
    assert by[("IB-PORT-DOWN", "mlx5_3")].severity == Severity.CRIT
    assert "cable, transceiver or switch port" in by[("IB-PORT-DOWN", "mlx5_3")].summary
    assert by[("IB-PORT-DEGRADED", "mlx5_2")].severity == Severity.WARN


def test_ib_check_selector_and_no_ports(sysroot, tmp_path):
    res = health.check(FakeRunner(table=host_table()), None, selector="0x0002c90300a0117c",
                       sysfs_root=str(sysroot))
    assert [p["ca"] for p in res.data["ports"]] == ["mlx5_7"]
    res = health.check(FakeRunner(), None, selector="mlx5_99", sysfs_root=str(sysroot))
    assert res.status == Status.ERROR and "mlx5_99" in res.note
    assert health.check(FakeRunner(), None, sysfs_root=str(tmp_path / "empty")).status == Status.SKIPPED


def test_rx_below_alarm_is_critical():
    ml = parse.parse_mlxlink(fixture("mlxlink-host-active.txt").replace(
        "1.956,1.973,2.057,1.951", "-7.000,1.973,2.057,1.951"))
    f = {x.code: x for x in health._optics_findings(ml, "p", "host", {})}
    assert f["IB-HOST-RX-POWER-LOW"].severity == Severity.CRIT
    assert "IB-HOST-RX-LANE-SPREAD" in f


def test_healthy_optics_produce_nothing():
    ml = parse.parse_mlxlink(fixture("mlxlink-host-active.txt"))
    assert health._optics_findings(ml, "p", "host", {}) == []


def test_watch_records_flaps(sysroot):
    state = sysroot / "class/infiniband/mlx5_7/ports/1/state"
    downed = sysroot / "class/infiniband/mlx5_7/ports/1/counters/link_downed"
    downed.write_text("10\n")
    steps = iter([("1: DOWN", "10"), ("4: ACTIVE", "11"), ("4: ACTIVE", "11")])

    def fake_sleep(_):
        s, d = next(steps)
        state.write_text(s + "\n")
        downed.write_text(d + "\n")

    times = iter(NOW + dt.timedelta(seconds=i) for i in range(100))
    out = io.StringIO()
    events = watch.watch(out, interval=1, duration=3, selector="ibp245s0", sysfs_root=str(sysroot),
                         clock=lambda: next(times), sleep=fake_sleep)
    assert [e["changes"].get("state") for e in events][:2] == [("ACTIVE", "DOWN"), ("DOWN", "ACTIVE")]
    assert events[1]["changes"]["link_downed"] == (10, 11)
    assert "link_downed 10 -> 11" in out.getvalue()


def test_ib_check_counts(sysroot):
    res = health.check(FakeRunner(table=host_table()), None, sysfs_root=str(sysroot))
    assert "IB-ERRORS-SYMBOL-ERROR" in codes(res.findings)


def test_peer_probe_uses_the_checked_port_in_the_directed_route():
    t = {k.replace("-P 1 -D nodeinfo 0,1", "-P 2 -D nodeinfo 0,2")
          .replace("-P 1 -D nodedesc 0,1", "-P 2 -D nodedesc 0,2")
          .replace("-P 1 -D portinfo 0,1 0", "-P 2 -D portinfo 0,2 0")
          .replace("perfquery -C mlx5_7 -P 1", "perfquery -C mlx5_7 -P 2"): v
         for k, v in host_table().items()}
    pr = peer.probe(FakeRunner(table=t), "mlx5_7", 2, with_mlxlink=False)
    assert (pr.port, pr.lid) == (22, 2) and pr.counters["LinkDownedCounter"] == 255


def test_mstlink_is_used_when_mlxlink_is_missing(sysroot):
    t = {k.replace("mlxlink ", "mstlink ", 1) if k.startswith("mlxlink ") else k: v
         for k, v in host_table().items()}
    r = FakeRunner(table=t, missing=("mlxlink",))
    res = health.check(r, None, selector="mlx5_7", sysfs_root=str(sysroot))
    port = res.data["ports"][0]
    assert port["mlxlink_cmd"].startswith("mstlink -d 0000:f5:00.0")
    assert port["peer"]["mlxlink_cmd"].startswith("mstlink -d lid-2,mlx5_7,1 -p 11/2")
    assert "IB-PEER-RX-POWER-MARGINAL" in codes(res.findings)


def test_without_ib_umad_switch_reads_are_skipped_once(tmp_path):
    root = tmp_path / "sys"
    make_port(root, "mlx5_0", "0000:1c:00.0", "ibp28s0", "0x0002c90300a00001")
    make_port(root, "mlx5_1", "0000:2c:00.0", "ibp44s0", "0x0002c90300a00002")
    r = FakeRunner(table=host_table())
    res = health.check(r, None, with_mlxlink=False, sysfs_root=str(root))
    assert codes(res.findings).count("IB-NO-UMAD") == 1
    assert not any(c.argv[0] == "smpquery" for c in r.log)  # no futile MAD attempts
    assert all("ib_umad" in p["peer_skipped"] for p in res.data["ports"])


def test_strip_ansi_from_mstlink():
    assert parse.strip_ansi("State : \x1b[32mActive\x1b[0m") == "State : Active"


def test_switch_side_history_is_info_when_host_saw_no_drops(tmp_path):
    from conftest import add_umad

    root = tmp_path / "sys"
    make_port(root, "mlx5_7", "0000:f5:00.0", "ibp245s0", "0x0002c90300a0117c")  # host link_downed 0
    add_umad(root, 1)
    res = health.check(FakeRunner(table=host_table()), None, sysfs_root=str(root))
    f = {x.code: x for x in res.findings}
    assert f["IB-PEER-LINK-DOWNED-COUNTER"].severity == Severity.INFO
    assert "probably earlier reboots" in f["IB-PEER-LINK-DOWNED-COUNTER"].summary
    assert f["IB-PEER-LINK-DOWN-COUNTER"].severity == Severity.INFO
    assert f["IB-PEER-MLXLINK-RECOMMENDATION"].severity == Severity.WARN  # signal quality still counts


def test_back_to_back_peer_is_a_host_adapter_with_counters(sysroot):
    ca_info = fixture("smpquery-nodeinfo-switch.txt").replace("Switch", "Channel Adapter").replace(
        "LocalPort:.......................22", "LocalPort:.......................1")
    t = host_table({
        "smpquery -C mlx5_7 -P 1 -D nodeinfo 0,1": (0, ca_info),
        "smpquery -C mlx5_7 -P 1 -D nodedesc 0,1": (0, "Node Description:................peer-host mlx5_3\n"),
        "smpquery -C mlx5_7 -P 1 -D portinfo 0,1 1": (0, "Lid:.............................17\n"),
        "perfquery -C mlx5_7 -P 1 17 1": (0, "LinkDownedCounter:...............3\n"),
    })
    r = FakeRunner(table=t)
    pr = peer.probe(r, "mlx5_7", 1)
    assert (pr.is_switch, pr.lid, pr.port) == (False, 17, 1)
    assert pr.counters["LinkDownedCounter"] == 3
    assert "back-to-back" in pr.location and pr.mlxlink_cmd is None
    assert not any(c.argv[0] == "mlxlink" and "lid-" in " ".join(c.argv) for c in r.log)


def test_speed_is_compared_within_the_same_adapter_model(tmp_path):
    root = tmp_path / "sys"
    for i in range(3):
        make_port(root, f"mlx5_{i}", f"0000:1{i}:00.0", f"ibp{i}", f"0x0002c90300a0000{i}")
    for i in range(3, 5):  # a second adapter model, deliberately 2X HDR
        make_port(root, f"mlx5_{i}", f"0000:2{i}:00.0", f"ibq{i}", f"0x0002c90300a0000{i}",
                  rate="100 Gb/sec (2X HDR)")
        (root / f"class/infiniband/mlx5_{i}/board_id").write_text("MT_0000001121\n")
    res = health.check(FakeRunner(), None, with_peer=False, with_mlxlink=False, sysfs_root=str(root))
    assert "IB-PORT-DEGRADED" not in codes(res.findings)
    make_port(root, "mlx5_9", "0000:29:00.0", "ibp9", "0x0002c90300a00009", rate="200 Gb/sec (4X HDR)")
    res = health.check(FakeRunner(), None, with_peer=False, with_mlxlink=False, sysfs_root=str(root))
    assert [f.evidence["ca"] for f in res.findings if f.code == "IB-PORT-DEGRADED"] == ["mlx5_9"]


def test_same_small_link_downed_on_most_rails_is_boot_noise(tmp_path):
    root = tmp_path / "sys"
    for i in range(6):
        make_port(root, f"mlx5_{i}", f"0000:1{i}:00.0", f"ibp{i}", f"0x0002c90300a0000{i}",
                  counters={"link_downed": 2})
    make_port(root, "mlx5_7", "0000:17:00.0", "ibp7", "0x0002c90300a00007", counters={"link_downed": 40})
    res = health.check(FakeRunner(), None, with_peer=False, with_mlxlink=False, sysfs_root=str(root))
    sev = {f.evidence["ca"]: f.severity for f in res.findings if f.code == "IB-LINK-DOWNED"}
    assert sev["mlx5_0"] == Severity.INFO and sev["mlx5_7"] == Severity.WARN


def test_init_with_physical_link_up_means_no_subnet_manager(tmp_path):
    root = tmp_path / "sys"
    make_port(root, "mlx5_0", "0000:1c:00.0", "ibp28s0", "0x0002c90300a00001", state="2: INIT", phys="5: LinkUp")
    res = health.check(FakeRunner(), None, with_peer=False, with_mlxlink=False, sysfs_root=str(root))
    f = {x.code: x for x in res.findings}
    assert f["IB-PORT-NO-SM"].severity == Severity.CRIT and "subnet manager" in f["IB-PORT-NO-SM"].summary
    assert "IB-PORT-DOWN" not in f


def test_boot_noise_is_judged_per_adapter_model(tmp_path):
    root = tmp_path / "sys"
    for i in range(8):  # GPU rails: all went down twice (the far-end host rebooted)
        make_port(root, f"mlx5_{i}", f"0000:1{i}:00.0", f"ibp{i}", f"0x0002c90300a0000{i}",
                  counters={"link_downed": 2})
    for i in range(8, 12):  # a different adapter model, untouched
        make_port(root, f"mlx5_{i}", f"0000:2{i - 8}:00.0", f"ibq{i}", f"0x0002c90300a000{i:02x}",
                  rate="100 Gb/sec (2X HDR)")
        (root / f"class/infiniband/mlx5_{i}/board_id").write_text("MT_0000001121\n")
    res = health.check(FakeRunner(), None, with_peer=False, with_mlxlink=False, sysfs_root=str(root))
    downed = [f for f in res.findings if f.code == "IB-LINK-DOWNED"]
    assert len(downed) == 8 and all(f.severity == Severity.INFO for f in downed)
    assert "far end" in downed[0].summary
