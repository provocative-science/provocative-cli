"""Build the single-file provocative.pyz.

`python -m zipapp -m pkg:fn` calls fn() but drops its return value, so every run would exit 0.
This writes a __main__ that passes the exit code through.

Usage: python3 tools/build_zipapp.py [OUTPUT]   (default dist/provocative.pyz)
"""

import shutil
import sys
import tempfile
import zipapp
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def build(out: Path) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        stage = Path(td) / "app"
        shutil.copytree(ROOT / "src" / "provocative_cli", stage / "provocative_cli",
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        (stage / "__main__.py").write_text(
            "import sys\nfrom provocative_cli.cli import main\nsys.exit(main())\n")
        zipapp.create_archive(stage, out, interpreter="/usr/bin/env python3", compressed=True)
    out.chmod(0o755)
    return out


if __name__ == "__main__":
    print(build(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "dist" / "provocative.pyz"))
