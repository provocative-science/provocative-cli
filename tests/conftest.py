from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, List, Optional

import pytest

from provocative_cli.runner import FakeRunner

FIX = Path(__file__).parent / "fixtures"


def fixture(name: str) -> str:
    return (FIX / name).read_text()


def make_port(
    root: Path,
    ca: str,
    pci: str,
    netdev: Optional[str],
    guid: str,
    state: str = "4: ACTIVE",
    phys: str = "5: LinkUp",
    rate: str = "400 Gb/sec (4X NDR)",
    link_layer: str = "InfiniBand",
    counters: Optional[Dict[str, int]] = None,
) -> None:
    """Create /sys/class/infiniband/<ca>/ports/1 the way the kernel lays it out."""
    dev = root / "devices" / "pci0000:00" / pci
    (dev / "net").mkdir(parents=True, exist_ok=True)
    if netdev:
        (dev / "net" / netdev).mkdir(exist_ok=True)
    cdir = root / "class" / "infiniband" / ca
    pdir = cdir / "ports" / "1"
    (pdir / "counters").mkdir(parents=True)
    (pdir / "gids").mkdir()
    (pdir / "hw_counters").mkdir()
    os.symlink(dev, cdir / "device")
    g = guid[2:]
    colon = ":".join(g[i:i + 4] for i in range(0, 16, 4))
    (cdir / "node_guid").write_text(colon + "\n")
    (cdir / "fw_ver").write_text("28.47.2682\n")
    (cdir / "board_id").write_text("MT_0000000838\n")
    (cdir / "hca_type").write_text("MT4129\n")
    (pdir / "state").write_text(state + "\n")
    (pdir / "phys_state").write_text(phys + "\n")
    (pdir / "rate").write_text(rate + "\n")
    (pdir / "link_layer").write_text(link_layer + "\n")
    (pdir / "lid").write_text("0x1a\n")
    (pdir / "sm_lid").write_text("0x1\n")
    (pdir / "gids" / "0").write_text("fe80:0000:0000:0000:" + colon + "\n")
    base = {"link_downed": 0, "link_error_recovery": 0, "symbol_error": 0, "port_rcv_errors": 0}
    base.update(counters or {})
    for k, v in base.items():
        (pdir / "counters" / k).write_text(f"{v}\n")
    (pdir / "hw_counters" / "out_of_buffer").write_text("0\n")


@pytest.fixture
def sysroot(tmp_path: Path) -> Path:
    """Two IB rails (one healthy, one flapping) and one Ethernet RDMA port."""
    root = tmp_path / "sys"
    make_port(root, "mlx5_0", "0000:1c:00.0", "ibp28s0", "0x0002c90300a00001")
    make_port(root, "mlx5_7", "0000:f5:00.0", "ibp245s0", "0x0002c90300a0117c",
              counters={"link_downed": 255, "link_error_recovery": 3, "symbol_error": 40})
    make_port(root, "mlx5_bond_0", "0000:9a:00.0", "bond0", "0x0002c90300b00001",
              link_layer="Ethernet", rate="25 Gb/sec (1X EDR)")
    add_umad(root, 2)
    return root


def add_umad(root: Path, n: int) -> None:
    for i in range(n):
        (root / "class" / "infiniband_mad" / f"umad{i}").mkdir(parents=True, exist_ok=True)


LSPCI_TWO_GPUS = "1b:00.0 0302: 10de:2901 (rev a1)\nf4:00.0 0302: 10de:2901 (rev a1)\n"


def host_table(extra: Optional[Dict[str, object]] = None) -> Dict[str, object]:
    t: Dict[str, object] = {
        "nvidia-smi --query-gpu=*": (0, fixture("nvidia-smi-query-gpu.csv")),
        "nvidia-smi --query-remapped-rows=*": (0, fixture("nvidia-smi-remapped-rows.csv")),
        "nvidia-smi -q": (0, fixture("nvidia-smi-q.txt")),
        "nvidia-smi nvlink --status": (0, fixture("nvidia-smi-nvlink-status.txt")),
        "nvidia-smi nvlink --errorcounters": (0, fixture("nvidia-smi-nvlink-errorcounters.txt")),
        "lspci -n -d 10de:": (0, LSPCI_TWO_GPUS),
        "journalctl _TRANSPORT=kernel*": (0, fixture("journal-kernel.txt")),
        "smpquery -C mlx5_7 -P 1 -D nodeinfo 0,1": (0, fixture("smpquery-nodeinfo-switch.txt")),
        "smpquery -C mlx5_7 -P 1 -D nodedesc 0,1": (0, fixture("smpquery-nodedesc.txt")),
        "smpquery -C mlx5_7 -P 1 -D portinfo 0,1 0": (0, fixture("smpquery-portinfo0.txt")),
        "perfquery -C mlx5_7 -P 1 2 22": (0, fixture("perfquery-switch-port.txt")),
        "mlxlink -d 0000:f5:00.0 -m -e -c": (0, fixture("mlxlink-host-active.txt")),
        "mlxlink -d lid-2,mlx5_7,1 -p 11/2 -m -e -c": (0, fixture("mlxlink-peer-marginal.txt")),
        "mlxlink -d 0000:1c:00.0 -m -e -c": (0, fixture("mlxlink-host-active.txt")),
        "smpquery -C mlx5_0 -P 1 -D nodeinfo 0,1": (
            0, fixture("smpquery-nodeinfo-switch.txt").replace("LocalPort:.......................22",
                                                               "LocalPort:.......................1")),
        "smpquery -C mlx5_0 -P 1 -D nodedesc 0,1": (0, fixture("smpquery-nodedesc.txt")),
        "smpquery -C mlx5_0 -P 1 -D portinfo 0,1 0": (0, fixture("smpquery-portinfo0.txt")),
        "perfquery -C mlx5_0 -P 1 2 1": (
            0, "PortSelect:......................1\nLinkDownedCounter:...............0\n"),
        "mlxlink -d lid-2,mlx5_0,1 -p 1 -m -e -c": (0, fixture("mlxlink-host-active.txt")),
    }
    t.update(extra or {})
    return t


@pytest.fixture
def runner() -> FakeRunner:
    return FakeRunner(table=host_table(), missing=("dmesg",))


def codes(findings: List[object]) -> List[str]:
    return [f.code for f in findings]  # type: ignore[attr-defined]
