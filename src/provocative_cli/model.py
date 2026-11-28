"""Result model shared by every check: findings, check results and the overall report."""

from __future__ import annotations

import enum
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

SCHEMA = "provocative.report/1"


class Severity(enum.IntEnum):
    """Ordered so that max() gives the worst severity."""

    OK = 0
    INFO = 1
    WARN = 2
    CRIT = 3

    def __str__(self) -> str:  # pragma: no cover - trivial
        return self.name


@dataclass
class Finding:
    """One thing worth telling a human about.

    ``code`` is a stable identifier (e.g. ``GPU-ROW-REMAP-PENDING``) that support
    staff and scripts can match on; ``summary`` is one line; ``action`` says what to
    do next; ``evidence`` holds the exact values the finding was derived from.
    """

    severity: Severity
    code: str
    component: str
    summary: str
    action: str = ""
    evidence: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["severity"] = self.severity.name
        return d


class Status(str, enum.Enum):
    RAN = "ran"
    SKIPPED = "skipped"  # not applicable (no GPUs, no IB devices) or switched off
    UNAVAILABLE = "unavailable"  # a required tool or permission is missing
    ERROR = "error"  # the check itself failed unexpectedly


@dataclass
class CheckResult:
    name: str
    status: Status
    findings: List[Finding] = field(default_factory=list)
    data: Dict[str, Any] = field(default_factory=dict)
    note: str = ""

    @property
    def worst(self) -> Severity:
        return max((f.severity for f in self.findings), default=Severity.OK)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "status": self.status.value,
            "worst": self.worst.name,
            "note": self.note,
            "findings": [f.to_dict() for f in self.findings],
            "data": self.data,
        }


@dataclass
class Report:
    tool_version: str
    collected_at: str
    host: Dict[str, Any]
    checks: List[CheckResult] = field(default_factory=list)
    commands: List[Dict[str, Any]] = field(default_factory=list)
    # The KernelLog the checks read; used by the bundle, never serialised.
    kernel_log: Optional[Any] = field(default=None, repr=False, compare=False)

    @property
    def findings(self) -> List[Finding]:
        out: List[Finding] = []
        for c in self.checks:
            out.extend(c.findings)
        return sorted(out, key=lambda f: (-int(f.severity), f.component, f.code))

    @property
    def worst(self) -> Severity:
        return max((c.worst for c in self.checks), default=Severity.OK)

    def check(self, name: str) -> Optional[CheckResult]:
        for c in self.checks:
            if c.name == name:
                return c
        return None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema": SCHEMA,
            "tool_version": self.tool_version,
            "collected_at": self.collected_at,
            "host": self.host,
            "worst": self.worst.name,
            "findings": [f.to_dict() for f in self.findings],
            "checks": [c.to_dict() for c in self.checks],
            "commands": self.commands,
        }


# Process exit codes (documented in README and `provocative --help`).
EXIT_OK = 0  # nothing above INFO
EXIT_WARN = 1  # at least one WARN finding
EXIT_USAGE = 2  # bad command line (argparse uses 2 as well)
EXIT_CRIT = 3  # at least one CRIT finding
EXIT_INCOMPLETE = 4  # nothing found, but a requested check could not run
EXIT_INTERNAL = 5  # bug in this tool


def exit_code_for(checks: List[CheckResult]) -> int:
    worst = max((c.worst for c in checks), default=Severity.OK)
    if worst >= Severity.CRIT:
        return EXIT_CRIT
    if worst >= Severity.WARN:
        return EXIT_WARN
    if any(c.status in (Status.UNAVAILABLE, Status.ERROR) for c in checks):
        return EXIT_INCOMPLETE
    return EXIT_OK
