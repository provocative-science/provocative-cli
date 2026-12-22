"""Tests of the container image itself (opt-in: set PROVOCATIVE_IMAGE to an image tag).

They need Docker and run without GPUs or InfiniBand:

* the image on the machine running the tests, exactly as a customer runs it;
* the image against a *simulated* GPU + InfiniBand host: a root filesystem whose nvidia-smi,
  smpquery, perfquery, mlxlink and journalctl are stubs printing the fixture outputs, plus a
  fake /sys tree. This exercises the container path end to end, including running the host's
  binaries through chroot.

    PROVOCATIVE_IMAGE=local/provocative-cli:dev pytest -m container
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import tarfile
from pathlib import Path

import pytest

IMAGE = os.environ.get("PROVOCATIVE_IMAGE")
FIX = Path(__file__).resolve().parents[1] / "fixtures"

pytestmark = [
    pytest.mark.container,
    pytest.mark.skipif(not IMAGE or not shutil.which("docker"), reason="set PROVOCATIVE_IMAGE (needs docker)"),
]

RUN = ["docker", "run", "--rm", "--privileged", "--network", "host"]


def docker(*args: str, check: bool = False, timeout: int = 600) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout, check=check)


def bundle_ledger(out: Path):
    files = list(out.glob("provocative-bundle-*.tar.gz"))
    assert len(files) == 1, files
    with tarfile.open(files[0]) as tar:
        names = {m.name.split("/", 1)[1]: m for m in tar.getmembers()}
        cap = json.loads(tar.extractfile(names["capture.json"]).read())
        rep = json.loads(tar.extractfile(names["report.json"]).read())
    return files[0], {e["file"]: e for e in cap["entries"]}, rep


def test_version_and_help():
    r = subprocess.run(["docker", "run", "--rm", IMAGE, "version"], capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout.startswith("provocative-cli ")
    assert "note:" not in r.stderr
    r = subprocess.run(["docker", "run", "--rm", IMAGE, "--help"], capture_output=True, text=True)
    assert r.returncode == 0 and "bundle" in r.stdout


def test_without_host_mount_says_so():
    r = subprocess.run(["docker", "run", "--rm", IMAGE, "--no-color", "doctor"], capture_output=True, text=True)
    assert "host's filesystem is not mounted" in r.stderr
    assert r.returncode in (0, 4)


def test_on_this_machine(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    r = subprocess.run(RUN + ["-v", "/:/host:ro", "-v", f"{out}:/out", IMAGE, "--no-color", "--since", "1d",
                              "bundle", "-o", "/out"], capture_output=True, text=True, timeout=900)
    assert r.returncode in (0, 1, 3, 4), r.stderr  # whatever this machine's health, it must finish
    assert "Capture report" in r.stdout
    path, ledger, rep = bundle_ledger(out)
    assert path.stat().st_uid == os.getuid()  # handed back to the user who owns /out
    assert rep["host"]["hostname"] == socket.gethostname()
    assert ledger["system/uname.txt"]["status"] == "captured"
    assert ledger["report.json"]["status"] == "captured"
    if Path("/usr/bin/dpkg-query").exists():
        assert ledger["system/packages.txt"]["via_host"] is True  # the host's packages, not the image's


# --- simulated GPU + InfiniBand host ---------------------------------------------------------

STUBS = {
    "nvidia-smi": r"""#!/bin/sh
case "$*" in
  *--query-gpu=*utilization.gpu*) cat /fixtures/nvidia-smi-query-gpu.csv ;;
  *--query-gpu=*) echo "index, pci.bus_id"; echo "0, 00000000:1B:00.0"; echo "1, 00000000:F4:00.0" ;;
  *--query-remapped-rows=*format=csv,noheader*) cat /fixtures/nvidia-smi-remapped-rows.csv ;;
  *--query-remapped-rows=*) echo "gpu_bus_id, pending"; cat /fixtures/nvidia-smi-remapped-rows.csv ;;
  "-q") cat /fixtures/nvidia-smi-q.txt ;;
  "topo -m") printf 'GPU0\tX\tNV18\nGPU1\tNV18\tX\n' ;;
  "nvlink --status") cat /fixtures/nvidia-smi-nvlink-status.txt ;;
  "nvlink --errorcounters") cat /fixtures/nvidia-smi-nvlink-errorcounters.txt ;;
  *) echo "stub nvidia-smi: unexpected $*" >&2; exit 2 ;;
esac
""",
    "journalctl": r"""#!/bin/sh
case "$*" in
  *_TRANSPORT=kernel*) cat /fixtures/journal-kernel.txt ;;
  *) echo "-- No entries --" ;;
esac
""",
    "smpquery": r"""#!/bin/sh
case "$*" in
  *nodeinfo*) if echo "$*" | grep -q mlx5_7; then cat /fixtures/smpquery-nodeinfo-switch.txt;
              else sed 's/LocalPort:\.*22/LocalPort:.......................1/' /fixtures/smpquery-nodeinfo-switch.txt; fi ;;
  *nodedesc*) cat /fixtures/smpquery-nodedesc.txt ;;
  *portinfo*) cat /fixtures/smpquery-portinfo0.txt ;;
  *) exit 2 ;;
esac
""",
    "perfquery": "#!/bin/sh\ncat /fixtures/perfquery-switch-port.txt\n",
    "mlxlink": r"""#!/bin/sh
case "$*" in
  *lid-*) cat /fixtures/mlxlink-peer-marginal.txt ;;
  *) cat /fixtures/mlxlink-host-active.txt ;;
esac
""",
    "lspci": r"""#!/bin/sh
case "$*" in
  "-n -d 10de:") printf '1b:00.0 0302: 10de:2901 (rev a1)\nf4:00.0 0302: 10de:2901 (rev a1)\n' ;;
  "-tv") echo "-[0000:00]-+-1b.0  NVIDIA Corporation Device 2901" ;;
  *) echo "stub lspci $*" ;;
esac
""",
}


def _port(root: Path, ca: str, pci: str, netdev: str, guid: str, counters=None):
    dev = root / "devices" / "pci0000:00" / pci
    (dev / "net" / netdev).mkdir(parents=True)
    cdir = root / "class" / "infiniband" / ca
    pdir = cdir / "ports" / "1"
    (pdir / "counters").mkdir(parents=True)
    (pdir / "gids").mkdir()
    os.symlink(os.path.relpath(dev, cdir), cdir / "device")  # relative: valid inside the container
    g = guid[2:]
    colon = ":".join(g[i:i + 4] for i in range(0, 16, 4))
    (cdir / "node_guid").write_text(colon + "\n")
    for f, v in (("state", "4: ACTIVE"), ("phys_state", "5: LinkUp"), ("rate", "400 Gb/sec (4X NDR)"),
                 ("link_layer", "InfiniBand"), ("lid", "0x1a"), ("sm_lid", "0x1")):
        (pdir / f).write_text(v + "\n")
    (pdir / "gids" / "0").write_text("fe80:0000:0000:0000:" + colon + "\n")
    for k, v in {"link_downed": 0, "symbol_error": 0, **(counters or {})}.items():
        (pdir / "counters" / k).write_text(f"{v}\n")
    (root / "class" / "infiniband_mad" / f"umad{ca[-1]}").mkdir(parents=True, exist_ok=True)


@pytest.fixture(scope="module")
def fakehost(tmp_path_factory):
    root = tmp_path_factory.mktemp("fakehost") / "root"
    root.mkdir()
    cid = docker("create", IMAGE, check=True).stdout.strip()  # the image's own rootfs as the host OS
    try:
        exp = subprocess.Popen(["docker", "export", cid], stdout=subprocess.PIPE)
        subprocess.run(["tar", "-x", "-C", str(root), "--exclude=dev/*"], stdin=exp.stdout, check=True)
        exp.wait()
    finally:
        docker("rm", "-f", cid)
    (root / "etc" / "hostname").write_text("fake-gpu-host\n")
    (root / "fixtures").mkdir()
    for f in FIX.iterdir():
        shutil.copy(f, root / "fixtures" / f.name)
    sbin = root / "usr" / "local" / "sbin"  # first in the host search path: stubs win
    sbin.mkdir(parents=True, exist_ok=True)
    for name, body in STUBS.items():
        p = sbin / name
        p.write_text(body)
        p.chmod(0o755)
    sysroot = root / "sys-fixture"
    _port(sysroot, "mlx5_0", "0000:1c:00.0", "ibp28s0", "0x0002c90300a00001")
    _port(sysroot, "mlx5_7", "0000:f5:00.0", "ibp245s0", "0x0002c90300a0117c",
          counters={"link_downed": 255, "link_error_recovery": 3})
    yield root
    subprocess.run(["chmod", "-R", "u+w", str(root)], check=False)


def test_simulated_gpu_ib_host(fakehost, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    r = subprocess.run(
        ["docker", "run", "--rm", "--privileged", "-v", f"{fakehost}:/host:ro", "-v", f"{out}:/out", IMAGE,
         "--prefer-host-tools", "--sysfs-root", "/host/sys-fixture", "--since", "520w", "--no-color",
         "bundle", "-o", "/out"], capture_output=True, text=True, timeout=900)
    assert r.returncode == 3, r.stdout + r.stderr  # CRIT: the GPU asks for Drain and Reset
    out_text = r.stdout
    assert "host fake-gpu-host" in out_text
    assert "row remap is pending" in out_text
    assert "cage 11 receptacle 2" in out_text
    assert "Capture report" in out_text
    path, ledger, rep = bundle_ledger(out)
    codes = {f["code"] for f in rep["findings"]}
    assert {"GPU-ROW-REMAP-PENDING", "GPU-RECOVERY-ACTION", "GPU-XID-48", "IB-LINK-DOWNED",
            "IB-PEER-LINK-DOWNED-COUNTER", "IB-PEER-RX-POWER-MARGINAL"} <= codes
    assert ledger["gpu/nvidia-smi-topo.txt"]["status"] == "captured"
    assert ledger["gpu/nvidia-smi-topo.txt"]["via_host"] is True  # host binary through chroot
    assert ledger["gpu/nvidia-smi-q.txt"]["status"] == "captured"
    assert ledger["ib/mlxlink-host-mlx5_7_1_ibp245s0.txt"]["status"] == "captured"
    assert ledger["ib/peer-mlx5_7_1_ibp245s0-perfquery.txt"]["status"] == "captured"
    assert ledger["logs/kernel.txt"]["status"] == "captured"
    with tarfile.open(path) as tar:
        body = "".join(tar.extractfile(m).read().decode("utf-8", "replace")
                       for m in tar.getmembers() if m.isfile() and not m.name.endswith(".gz"))
    assert "train.py" not in body and "secret-customer-model" not in body

    rv = subprocess.run(["docker", "run", "--rm", "-v", f"{out}:/out", IMAGE, "bundle", "--review",
                         f"/out/{path.name}"], capture_output=True, text=True)
    assert rv.returncode == 0 and "Capture report" in rv.stdout and "CAPTURE_REPORT.txt" in rv.stdout
