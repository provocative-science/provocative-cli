"""The agent skills must agree with the code. Each test names what drifted when it fails."""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest

from provocative_cli import cli, model

ROOT = Path(__file__).resolve().parents[2]
GUIDES = ROOT / "src" / "provocative_cli" / "guides"
SKILLS = ROOT / ".claude" / "skills"
SRC = "\n".join(p.read_text() for p in (ROOT / "src" / "provocative_cli").rglob("*.py"))
SKILL_FILES = {"provocative-health-check": "health-check.md", "provocative-support-bundle": "support-bundle.md",
               "provocative-cpu-clock": "cpu-clock.md"}
ALL_GUIDES = sorted(GUIDES.glob("*.md"))
SECTIONS = ["When to Use", "Prerequisites", "How to Run", "Procedure", "Pitfalls", "Verification"]


def frontmatter(text: str) -> dict:
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    assert m, "no frontmatter"
    fm, key = {}, None
    for line in m.group(1).splitlines():
        top = re.match(r"^([a-z_-]+):\s*(.*)$", line)
        if top:
            key = top.group(1)
            fm[key] = top.group(2)
        elif key:
            fm[key] += " " + line.strip()
    return fm


def test_skill_copies_match_the_shipped_guides():
    import sys

    sys.path.insert(0, str(ROOT / "tools"))
    try:
        import sync_skills
    finally:
        sys.path.pop(0)
    for src, dst in sync_skills.MAP.items():
        assert (SKILLS / dst).read_text() == (GUIDES / src).read_text(), \
            f".claude/skills/{dst} differs from guides/{src}: run tools/sync_skills.py"


@pytest.mark.parametrize("skill,file", sorted(SKILL_FILES.items()))
def test_skill_format(skill, file):
    text = (GUIDES / file).read_text()
    fm = frontmatter(text)
    assert fm["name"] == skill
    assert len(fm["description"]) <= 60 and fm["description"].endswith("."), fm["description"]
    for k in ("when_to_use", "arguments", "user-invocable", "metadata"):
        assert k in fm, f"frontmatter lacks {k}"
    assert "tags:" in text.split("---", 2)[1], "metadata.hermes.tags missing"
    assert len(text.splitlines()) <= 150
    heads = [h for h in re.findall(r"^## (.+)$", text, re.M)]
    assert heads == SECTIONS, heads
    assert "../_shared/reference/cli.md" in text


def _commands(text: str):
    """Every `provocative ...` command shown in a code block or in backticks."""
    found = set()
    for line in re.findall(r"^\s{4,}(?:nohup )?(?:sudo )?(provocative .+)$", text, re.M):
        found.add(re.split(r" > | #|\s+2>&1", line)[0].strip())  # drop redirections and comments
    for cmd in re.findall(r"`(?:sudo )?(provocative [^`]+)`", text):
        found.add(cmd.strip())
    return sorted(found)


SAMPLES = {"<path>": "/tmp/x.tar.gz", "<port>": "mlx5_7", "<name>": "bundle", "<index>": "0",
           "<port from the finding, e.g. mlx5_7 or ibp245s0>": "mlx5_7"}


@pytest.mark.parametrize("guide", ALL_GUIDES, ids=lambda p: p.name)
def test_documented_commands_parse(guide):
    parser = cli._parser()
    cmds = _commands(guide.read_text())
    for cmd in cmds:
        for k, v in SAMPLES.items():
            cmd = cmd.replace(k, v)
        if "<" in cmd or "|" in cmd:
            continue  # prose like `provocative <command>`
        argv = shlex.split(cmd)[1:]
        try:
            parser.parse_args(argv)
        except SystemExit as exc:
            pytest.fail(f"{guide.name}: `{cmd}` does not parse (exit {exc.code})")


def test_documented_commands_exist_at_all():
    assert len(_commands((GUIDES / "support-bundle.md").read_text())) >= 4  # the test above is not vacuous
    assert "provocative ib watch <port> --duration 30m" in _commands((GUIDES / "health-check.md").read_text())


def emitted_codes() -> set:
    """Every finding code the tool can emit: literals plus the generated IB families."""
    codes = set(re.findall(r'"((?:GPU|IB|CPU)-[A-Z0-9]+(?:-[A-Z0-9]+)*)"', SRC))
    for suffix in re.findall(r'f"\{tag\}-([A-Z-]+)"', SRC):
        codes |= {f"IB-HOST-{suffix}", f"IB-PEER-{suffix}"}
    for counter in re.findall(r'\("([A-Za-z]+Counter|[A-Za-z]+Errors)", Severity\.', SRC):
        codes.add("IB-PEER-" + re.sub(r"(?<!^)(?=[A-Z])", "-", counter).upper())
    return codes


@pytest.mark.parametrize("guide", ALL_GUIDES, ids=lambda p: p.name)
def test_finding_codes_exist(guide):
    known = emitted_codes()
    for code in re.findall(r"`((?:GPU|IB|CPU)-[A-Z0-9-]+)`", guide.read_text()):
        if code.endswith("-"):
            continue
        assert code in known, f"{guide.name} mentions {code}, which the code never emits"


def test_exit_code_table_matches_the_code():
    text = (GUIDES / "cli.md").read_text()
    rows = dict(re.findall(r"^\| (\d) \| ([^|]+)\|", text, re.M))
    expected = {model.EXIT_OK: "healthy", model.EXIT_WARN: "WARN", model.EXIT_USAGE: "command-line",
                model.EXIT_CRIT: "CRIT", model.EXIT_INCOMPLETE: "could not run", model.EXIT_INTERNAL: "internal"}
    for code, word in expected.items():
        assert word in rows[str(code)], (code, rows.get(str(code)))
    assert cli.EPILOG.count("\n  ") >= 6


def test_result_kinds_table_matches_the_code():
    text = (GUIDES / "cli.md").read_text()
    kinds = set()
    for cell in re.findall(r"^\| ([A-Z, ]+) \|", text, re.M):
        kinds |= {k.strip() for k in cell.split(",") if k.strip()}
    emitted = set(re.findall(r'result_line\("([A-Z]+)"', SRC)) | {s.name for s in model.Severity}
    assert kinds - {"KIND", "OK", "INFO", "WARN", "CRIT"} <= emitted, kinds - emitted
    assert emitted - {"OK", "INFO", "WARN", "CRIT"} <= kinds, emitted - kinds


QUOTED = [
    ("health-check-reference.md", "note: not running as root"),
    ("health-check-reference.md", "note: the host's filesystem is not mounted at"),
    ("health-check-reference.md", "no IB port matches"),
    ("health-check-reference.md", "provocative-cli internal error"),
    ("health-check-reference.md", "kernel log not readable"),
    ("health-check-reference.md", "no link is up: normal for cards without an NVLink bridge"),
    ("health-check-reference.md", "no sample:"),
    ("support-bundle-reference.md", "ib_umad kernel module not loaded"),
    ("support-bundle-reference.md", "run outside the container for it"),
    ("support-bundle-reference.md", "needs root"),
    ("health-check.md", "[ib] skipped - no InfiniBand ports on this host"),
    ("health-check.md", "saturates at 255"),
    ("support-bundle.md", "RESULT: BUNDLE"),
    ("support-bundle.md", "RESULT: REVIEW exit=0"),
    ("support-bundle.md", "RESULT: PLAN exit=0 items="),
    ("cpu-clock-reference.md", "not present: the amd_hsmp kernel driver is not loaded"),
    ("cpu-clock-reference.md", "HSMP protocol version unreadable"),
    ("support-bundle.md", "after the window start"),
    ("cpu-clock-reference.md", "is older than Linux 6.9, whose amd_hsmp driver added AMD EPYC 9005"),
    ("cpu-clock-reference.md", "not supported by this CPU/driver (EINVAL)"),
    ("cpu-clock-reference.md", "no CPU of this socket is usable here"),
    ("cpu-clock.md", "a human loads amd_hsmp (sudo modprobe amd_hsmp), then: sudo provocative cpu"),
]


@pytest.mark.parametrize("guide,message", QUOTED)
def test_quoted_messages_are_real(guide, message):
    assert message in (GUIDES / guide).read_text(), f"{guide} no longer quotes {message!r}"
    probe = message.replace("RESULT: ", "").split(" exit")[0]
    probe = {"[ib] skipped - no InfiniBand ports on this host": "no InfiniBand ports on this host",
             "note: the host's filesystem is not mounted at": "the host's filesystem is not mounted at",
             "BUNDLE": '"BUNDLE"', "REVIEW": '"REVIEW"', "PLAN": '"PLAN"'}.get(probe, probe)
    assert probe in SRC, f"the code no longer prints {probe!r} ({guide})"


def test_guide_command_prints_every_guide(capsys):
    for name in cli.GUIDES:
        assert cli.main(["guide", name, "--reference"]) == 0
        out = capsys.readouterr().out
        assert out.rstrip().splitlines()[-1] == f"RESULT: GUIDE exit=0 name={name}"
        assert (GUIDES / cli.GUIDES[name][0]).read_text().splitlines()[0] in out


def test_every_warn_or_crit_code_has_a_row_in_table_1():
    """A small model looks the code up in table 1; a missing row leaves it guessing."""
    table = (GUIDES / "health-check-reference.md").read_text().split("## Table 2")[0]
    literal = set(re.findall(r'Severity\.(?:WARN|CRIT), "((?:GPU|IB|CPU)-[A-Z0-9-]+)"', SRC))
    generated = {c for c in emitted_codes() if c.startswith(("IB-HOST-", "IB-PEER-"))}
    info_only = {f"IB-{s}-RX-LANE-SPREAD" for s in ("HOST", "PEER")} | {
        "IB-PEER-SYMBOL-ERROR-COUNTER", "IB-PEER-PORT-RCV-ERRORS", "IB-PEER-LOCAL-LINK-INTEGRITY-ERRORS",
        "IB-PEER-UNKNOWN"}
    assert len(literal) >= 10 and len(generated) >= 12  # not vacuous
    missing = sorted(c for c in literal | (generated - info_only) if f"`{c}`" not in table)
    assert not missing, f"health-check-reference.md table 1 lacks: {missing}"


def test_cpu_limit_source_table_matches_hsmp_names():
    """Table 2 must name every source the code can print, and nothing else."""
    from provocative_cli.cpu import hsmp

    table = (GUIDES / "cpu-clock-reference.md").read_text().split("## Table 2")[1].split("## Table 3")[0]
    listed = set(re.findall(r"^\| `([^`]+)` \|", table, re.M)) - {"bit N"}
    assert listed == set(hsmp.FREQ_LIMIT_SOURCES)


def test_cpu_codes_have_rows_in_both_tables():
    codes = {c for c in emitted_codes() if c.startswith("CPU-")}
    assert len(codes) >= 6
    cpu_ref = (GUIDES / "cpu-clock-reference.md").read_text().split("## Table 2")[0]
    assert all(f"`{c}`" in cpu_ref for c in codes), sorted(c for c in codes if f"`{c}`" not in cpu_ref)
