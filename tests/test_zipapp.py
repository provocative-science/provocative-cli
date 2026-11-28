"""The single-file build must behave like the installed command, exit codes included."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_zipapp_passes_exit_codes_through(tmp_path):
    sys.path.insert(0, str(ROOT / "tools"))
    try:
        import build_zipapp
    finally:
        sys.path.pop(0)
    pyz = build_zipapp.build(tmp_path / "provocative.pyz")
    ok = subprocess.run([sys.executable, "-I", str(pyz), "version"], capture_output=True, text=True)
    assert ok.returncode == 0 and ok.stdout.startswith("provocative-cli ")
    bad = subprocess.run([sys.executable, "-I", str(pyz), "bundle", "--review", str(tmp_path / "nope.tar.gz")],
                         capture_output=True, text=True)
    assert bad.returncode == 2, bad.stderr  # a return value, not an argparse SystemExit
