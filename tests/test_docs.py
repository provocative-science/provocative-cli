"""Keep docs/findings.md and the code in step: every literal finding code must be documented."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_every_literal_finding_code_is_documented():
    doc = (ROOT / "docs" / "findings.md").read_text()
    src = "\n".join(p.read_text() for p in (ROOT / "src").rglob("*.py"))
    codes = set(re.findall(r'"((?:GPU|IB)-[A-Z0-9]+(?:-[A-Z0-9]+)+)"', src))
    assert codes, "pattern found nothing: the test would pass vacuously"
    missing = sorted(c for c in codes if f"`{c}`" not in doc)
    assert not missing, f"undocumented finding codes: {missing}"


def test_readme_documents_every_subcommand():
    from provocative_cli import cli

    readme = (ROOT / "README.md").read_text()
    parser = cli._parser()
    sub = next(a for a in parser._actions if a.__class__.__name__ == "_SubParsersAction")
    for name in sub.choices:
        if name == "version":
            continue
        assert f"provocative {name}" in readme, name
