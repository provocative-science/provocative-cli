from __future__ import annotations

import json
import tarfile

import pytest

from conftest import fixture, host_table
from provocative_cli import cli
from provocative_cli.model import EXIT_CRIT, EXIT_OK, EXIT_USAGE, EXIT_WARN
from provocative_cli.runner import FakeRunner

WINDOW = ["--since", "520w"]  # fixtures are dated 2026-11; keep them inside the window


def run(capsys, argv, runner=None):
    rc = cli.main(argv, runner=runner or FakeRunner(table=host_table(), missing=("dmesg",)))
    out = capsys.readouterr()
    return rc, out.out, out.err


@pytest.fixture
def base(sysroot, tmp_path):
    etc = tmp_path / "etc"
    etc.mkdir()
    (etc / "os-release").write_text('PRETTY_NAME="Ubuntu 24.04.3 LTS"\n')
    return ["--sysfs-root", str(sysroot), "--host-root", str(tmp_path)] + WINDOW


def test_doctor_json_before_and_after_subcommand(capsys, base):
    rc1, out1, _ = run(capsys, ["--json", "doctor"] + base)
    rc2, out2, _ = run(capsys, ["doctor", "--json"] + base)
    assert rc1 == rc2 == EXIT_CRIT  # GPU recovery action pending is critical
    d1, d2 = json.loads(out1), json.loads(out2)
    assert d1["schema"] == "provocative.report/1"
    assert {c["name"] for c in d1["checks"]} == {"gpu", "nvlink", "ib", "cpu"}  # cpu: SKIPPED, no CPU tree in sysroot
    assert d1["worst"] == d2["worst"] == "CRIT"
    assert "raw_q" not in out1 and "secret-customer-model" not in out1
    codes = {f["code"] for f in d1["findings"]}
    assert {"GPU-ROW-REMAP-PENDING", "IB-LINK-DOWNED", "IB-PEER-LINK-DOWNED-COUNTER"} <= codes


def test_default_command_is_doctor_text(capsys, base):
    rc, out, _ = run(capsys, base)
    assert rc == EXIT_CRIT
    assert "[gpu] ran" in out and "[ib] ran" in out
    assert "SXM8" in out and "Quantum-2" in out
    assert "sudo provocative bundle" in out


def test_gpu_xid_listing(capsys, base):
    rc, out, _ = run(capsys, ["gpu", "xid"] + base)
    assert "Xid 48" in out and "GPU1 SXM8" in out and "train.py" not in out
    rc, out, _ = run(capsys, ["gpu", "xid", "--json"] + base)
    assert [e["xid"] for e in json.loads(out)["events"]][:2] == [48, 171]


def test_ib_port_by_guid_shows_switch_side(capsys, base):
    rc, out, _ = run(capsys, ["ib", "port", "0x0002c90300a0117c", "--json"] + base)
    assert rc == EXIT_WARN
    d = json.loads(out)
    port = d["checks"][0]["data"]["ports"][0]
    assert port["ca"] == "mlx5_7"
    assert port["peer"]["port_label"] == "cage 11 receptacle 2"
    assert port["peer"]["counters"]["LinkDownedCounter"] == 255


def test_ib_port_unknown_is_usage_error(capsys, base):
    rc, _, err = run(capsys, ["ib", "port", "mlx5_99"] + base)
    assert rc == EXIT_USAGE and "mlx5_99" in err


def test_bad_duration_is_usage_error(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["--since", "forever", "doctor"], runner=FakeRunner())
    assert exc.value.code == EXIT_USAGE


def test_healthy_host_exits_zero(capsys, tmp_path):
    empty = tmp_path / "nosys"
    empty.mkdir()
    t = host_table({
        "nvidia-smi --query-gpu=*": (0, fixture("nvidia-smi-query-gpu.csv").splitlines()[0] + "\n"),
        "nvidia-smi --query-remapped-rows=*": (0, "00000000:1B:00.0, 0, 0, No, No\n"),
        "lspci -n -d 10de:": (0, "1b:00.0 0302: 10de:2901 (rev a1)\n"),
        "journalctl _TRANSPORT=kernel*": (0, "2026-11-27T10:00:00+0000 h kernel: hello\n"),
    })
    rc, out, _ = run(capsys, ["doctor", "--sysfs-root", str(empty)] + WINDOW,
                     FakeRunner(table=t, missing=("dmesg",)))
    assert rc == EXIT_OK, out
    assert "[ib] skipped - no InfiniBand ports" in out


def test_bundle_contents(capsys, base, tmp_path):
    out_file = tmp_path / "b.tar.gz"
    extra = {"uname -a": (0, "Linux gpu-host-01 6.8.0\n"), "ibstat": (0, "CA 'mlx5_7'\n"),
             "nvidia-smi topo -m": (0, "GPU0 X\n"),
             "systemctl status nvidia-fabricmanager --no-pager -l": (4, "", "Unit nvidia-fabricmanager.service could not be found."),
             "lspci -tv": (None, "-[0000:00]-+-00.0 partial\n")}  # rc None = killed by the timeout
    r = FakeRunner(table=host_table(extra), missing=("dmesg", "dmidecode", "ofed_info"))
    rc, out, err = run(capsys, ["bundle", "-o", str(out_file)] + base, r)
    assert rc == EXIT_CRIT
    assert "Collecting a support bundle" in err
    assert "Capture report" in out and "sha256  " in out
    assert f"provocative bundle --review {out_file}" in out
    assert oct(out_file.stat().st_mode & 0o777) == "0o600"
    with tarfile.open(out_file) as tar:
        names = {m.name.split("/", 1)[1]: m for m in tar.getmembers()}
        text = {n: tar.extractfile(m).read().decode() for n, m in names.items()}
    assert {"manifest.json", "report.json", "capture.json", "CAPTURE_REPORT.txt", "logs/kernel.txt",
            "gpu/nvidia-smi-q.txt", "gpu/nvidia-smi-topo.txt", "system/uname.txt", "ib/ibstat.txt",
            "ib/sysfs-ports.txt", "ib/mlxlink-host-mlx5_7_1_ibp245s0.txt",
            "ib/peer-mlx5_7_1_ibp245s0-perfquery.txt", "pci/lspci-tree.txt"} <= set(names)
    assert "system/dmidecode.txt" not in names  # missing -> listed in the ledger, no empty file
    ledger = {e["file"]: e for e in json.loads(text["capture.json"])["entries"]}
    assert ledger["system/dmidecode.txt"]["status"] == "missing"
    assert "dmidecode not installed" in ledger["system/dmidecode.txt"]["reason"]
    assert ledger["ib/ofed_info.txt"]["status"] == "missing"
    assert ledger["gpu/fabricmanager-status.txt"]["status"] == "skipped"
    assert "NVSwitch" in ledger["gpu/fabricmanager-status.txt"]["reason"]
    assert ledger["pci/lspci-tree.txt"]["status"] == "partial"
    assert ledger["gpu/nvidia-smi-topo.txt"]["status"] == "captured"
    assert "MISSING   system/dmidecode.txt" in text["CAPTURE_REPORT.txt"]
    assert "usb" not in text["logs/kernel.txt"] and "Xid" in text["logs/kernel.txt"]
    assert all("secret-customer-model" not in t and "train.py" not in t for t in text.values())
    manifest = json.loads(text["manifest.json"])
    assert manifest["files"]["report.json"]["bytes"] > 0
    assert manifest["capture_counts"]["missing"] >= 2
    assert any(c["argv"][0] == "smpquery" for c in manifest["commands"])

    rc, out, _ = run(capsys, ["bundle", "--review", str(out_file)])
    assert rc == EXIT_OK and "Capture report" in out and "CAPTURE_REPORT.txt" in out
    assert "dmidecode not installed" in out


def test_bundle_survives_a_crashing_item(capsys, base, tmp_path, monkeypatch):
    from provocative_cli import bundle

    def boom(*a, **k):
        raise RuntimeError("simulated failure")

    monkeypatch.setattr(bundle, "_pci_derived", boom)
    out_file = tmp_path / "b.tar.gz"
    rc, out, _ = run(capsys, ["bundle", "-o", str(out_file)] + base)
    assert out_file.exists()
    with tarfile.open(out_file) as tar:
        cap = json.loads(tar.extractfile([m for m in tar.getmembers() if m.name.endswith("capture.json")][0])
                         .read())
    errs = [e for e in cap["entries"] if e["file"] == "pci/internal-error.txt"]
    assert errs and "simulated failure" in errs[0]["reason"]


def test_bundle_plan_lists_items_and_availability(capsys, base):
    rc, out, _ = run(capsys, ["bundle", "--plan"] + base,
                     FakeRunner(table=host_table(), missing=("dmidecode", "dmesg")))
    assert rc == EXIT_OK
    assert "What `provocative bundle` will capture on this host" in out
    assert "system/dmidecode.txt" in out and "MISSING: dmidecode" in out
    assert "$ nvidia-smi topo -m" in out
    assert "InfiniBand ports: 2" in out
    assert "Never included: process names" in out
    rc, out, _ = run(capsys, ["bundle", "--plan", "--json"] + base)
    files = {i["file"] for i in json.loads(out)["items"]}
    assert "ib/ibstat.txt" in files


def test_bundle_review_rejects_non_bundles(capsys, tmp_path):
    bad = tmp_path / "x.tar.gz"
    bad.write_bytes(b"not a tarball")
    rc, _, err = run(capsys, ["bundle", "--review", str(bad)])
    assert rc == EXIT_USAGE and "cannot read" in err


def test_report_text(capsys, base, tmp_path):
    bundle = tmp_path / "x.tar.gz"
    bundle.write_bytes(b"abc")
    rc, out, _ = run(capsys, ["report", "--bundle", str(bundle)] + base)
    assert "*Health report*" in out
    assert "[CRIT]" in out and "serial=1650000000008" in out
    assert "peer=Quantum-2 Mellanox Technologies" in out
    assert "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad" in out  # sha256("abc")


def test_version(capsys):
    rc, out, _ = run(capsys, ["version"])
    assert rc == EXIT_OK and out.startswith("provocative-cli ")


def test_service_items_skip_when_unit_absent_and_explain_container_limits(tmp_path):
    from provocative_cli import capture
    from provocative_cli.runner import FakeRunner as FR

    host = tmp_path / "host"
    (host / "lib/systemd/system").mkdir(parents=True)
    r = FR(table={"systemctl status nvidia-persistenced --no-pager -l": (1, "", "Failed to connect to bus: No data available")})
    r.host_root = str(host)  # pretend we run in a container with the host at tmp/host
    ctx = {"gpu_present": True}
    ledger = capture.Ledger()
    items = {i.file: i for i in capture.build_plan(ctx)}
    capture.run_item(r, items["gpu/fabricmanager-status.txt"], ctx, ledger)
    assert ledger.entries[-1].status == "skipped" and "NVSwitch" in ledger.entries[-1].reason
    (host / "lib/systemd/system/nvidia-persistenced.service").write_text("[Unit]\n")
    capture.run_item(r, items["gpu/persistenced-status.txt"], ctx, ledger)
    assert ledger.entries[-1].status == "missing"
    assert "run outside the container" in ledger.entries[-1].reason


RESULT_RE = __import__("re").compile(r'^RESULT: [A-Z]+( [a-z_0-9]+=("[^"]*"|\S+))*$')


@pytest.mark.parametrize("argv,kind", [
    (["doctor"], "CRIT"),
    (["gpu"], "CRIT"),
    (["gpu", "xid"], "XID"),
    (["gpu", "nvlink"], "OK"),
    (["ib"], "WARN"),
    (["report"], "REPORT"),
    (["bundle", "--plan"], "PLAN"),
])
def test_every_command_ends_with_a_result_line(capsys, base, argv, kind):
    rc, out, _ = run(capsys, argv + base)
    last = out.rstrip("\n").splitlines()[-1]
    assert RESULT_RE.match(last), last
    assert last.startswith(f"RESULT: {kind}")
    if kind in ("CRIT", "WARN"):
        assert f"exit={rc}" in last and 'next="sudo provocative bundle"' in last


def test_bundle_and_review_result_lines(capsys, base, tmp_path):
    out_file = tmp_path / "b.tar.gz"
    rc, out, _ = run(capsys, ["bundle", "-o", str(out_file)] + base)
    last = out.rstrip("\n").splitlines()[-1]
    assert RESULT_RE.match(last) and last.startswith("RESULT: BUNDLE exit=3 health=CRIT")
    assert f"path={out_file}" in last and "missing=" in last and "sha256=" in last
    rc, out, _ = run(capsys, ["bundle", "--review", str(out_file)])
    last = out.rstrip("\n").splitlines()[-1]
    assert RESULT_RE.match(last) and last.startswith("RESULT: REVIEW exit=0")
