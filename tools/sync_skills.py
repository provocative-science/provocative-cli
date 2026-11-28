"""Copy the guides shipped inside the package to .claude/skills (the Hermes / Claude Code layout).

The package copy (src/provocative_cli/guides) is the source: `provocative guide` prints it on
hosts without this repository. tests/docs/test_skill_contract.py fails when the copies differ.

Usage: python3 tools/sync_skills.py
"""

import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
G = ROOT / "src" / "provocative_cli" / "guides"
S = ROOT / ".claude" / "skills"
MAP = {
    "health-check.md": "provocative-health-check/SKILL.md",
    "health-check-reference.md": "provocative-health-check/REFERENCE.md",
    "support-bundle.md": "provocative-support-bundle/SKILL.md",
    "support-bundle-reference.md": "provocative-support-bundle/REFERENCE.md",
    "cpu-clock.md": "provocative-cpu-clock/SKILL.md",
    "cpu-clock-reference.md": "provocative-cpu-clock/REFERENCE.md",
    "cli.md": "_shared/reference/cli.md",
}

if __name__ == "__main__":
    for src, dst in MAP.items():
        target = S / dst
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(G / src, target)
        print(f"{G / src} -> {target}")
