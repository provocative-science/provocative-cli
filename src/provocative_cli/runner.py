"""Running external commands safely and recording what was run.

Every command goes through :class:`Runner` so that

* no shell is ever involved (argv lists only),
* every command has a timeout,
* a missing binary is reported as such instead of raising,
* the support bundle can list exactly what was executed, with exit codes and timings.

Inside the container image the host's root filesystem is mounted read-only (``--host-root``,
normally ``/host``). A tool that the image lacks but the host has (the NVIDIA driver's
``nvidia-smi``, NVIDIA MFT's ``mlxlink``, the host's ``journalctl``) is then run with
``chroot <host-root> <tool>``, so the host's own, version-matched binary reads the host.

Tests substitute :class:`FakeRunner`, which answers from a table.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence, Tuple, Union

DEFAULT_TIMEOUT = 60.0

# Extra directories searched for vendor tools that are often not on a sudo PATH.
EXTRA_PATHS = ("/usr/sbin", "/sbin", "/usr/local/sbin", "/usr/local/bin", "/opt/mellanox/bin")
# Where tools are looked for on the host when running inside the container.
HOST_PATHS = ("/usr/local/sbin", "/usr/local/bin", "/usr/sbin", "/usr/bin", "/sbin", "/bin",
              "/opt/mellanox/bin")
HOST_ENV_PATH = ":".join(HOST_PATHS)


@dataclass
class CmdResult:
    argv: List[str]
    rc: Optional[int]
    stdout: str = ""
    stderr: str = ""
    duration_s: float = 0.0
    missing: bool = False  # binary not found
    timed_out: bool = False
    via_host: bool = False  # ran the host's binary through chroot (container mode)

    @property
    def ok(self) -> bool:
        return self.rc == 0 and not self.missing and not self.timed_out

    def describe_failure(self) -> str:
        if self.missing:
            return f"{self.argv[0]}: not installed"
        if self.timed_out:
            return f"{' '.join(self.argv)}: timed out after {self.duration_s:.0f}s"
        err = (self.stderr or self.stdout).strip().splitlines()
        tail = err[-1] if err else ""
        return f"{' '.join(self.argv)}: exit {self.rc}" + (f" ({tail})" if tail else "")

    def record(self) -> Dict[str, object]:
        return {
            "argv": self.argv,
            "rc": self.rc,
            "duration_s": round(self.duration_s, 3),
            "missing": self.missing,
            "timed_out": self.timed_out,
            "via_host": self.via_host,
        }


class Runner:
    """Executes commands and keeps a log of them (``self.log``)."""

    def __init__(self, default_timeout: float = DEFAULT_TIMEOUT, host_root: str = "/",
                 prefer_host: bool = False) -> None:
        self.default_timeout = default_timeout
        self.host_root = os.path.abspath(host_root or "/")
        self.prefer_host = prefer_host
        self.log: List[CmdResult] = []

    @property
    def in_container(self) -> bool:
        return self.host_root != "/"

    def _local(self, name: str) -> Optional[str]:
        found = shutil.which(name)
        if found:
            return found
        for d in EXTRA_PATHS:
            p = os.path.join(d, name)
            if os.path.isfile(p) and os.access(p, os.X_OK):
                return p
        return None

    def host_path(self, path: str) -> str:
        """Map an absolute path on the host to where it is visible to us."""
        return os.path.join(self.host_root, path.lstrip("/"))

    def _host_is_executable(self, path: str) -> bool:
        """Follow symlinks *inside* the host root (absolute targets are re-rooted)."""
        for _ in range(16):
            real = self.host_path(path)
            try:
                st = os.lstat(real)
            except OSError:
                return False
            if os.path.islink(real):
                target = os.readlink(real)
                path = target if target.startswith("/") else os.path.join(os.path.dirname(path), target)
                path = os.path.normpath(path)
                continue
            return os.path.isfile(real) and bool(st.st_mode & 0o111)
        return False

    def _host(self, name: str) -> Optional[str]:
        if not self.in_container:
            return None
        for d in HOST_PATHS:
            p = f"{d}/{name}"
            if self._host_is_executable(p):
                return p
        return None

    def resolve(self, name: str) -> Optional[Tuple[str, bool]]:
        """(path, via_host) for a tool, or None when neither image nor host has it."""
        order = (self._host, self._local) if self.prefer_host else (self._local, self._host)
        for fn in order:
            p = fn(name)
            if p:
                return p, fn == self._host
        return None

    def resolve_host(self, name: str) -> Optional[Tuple[str, bool]]:
        """Like resolve(), but in a container only the host's binary counts (package lists,
        service status: the image's own answer would describe the image, not the host)."""
        if not self.in_container:
            return self.resolve(name)
        p = self._host(name)
        return (p, True) if p else None

    def which(self, name: str) -> Optional[str]:
        r = self.resolve(name)
        return r[0] if r else None

    def has(self, name: str) -> bool:
        return self.resolve(name) is not None

    def run(self, argv: Sequence[str], timeout: Optional[float] = None,
            host_only: bool = False) -> CmdResult:
        argv = [str(a) for a in argv]
        found = self.resolve_host(argv[0]) if host_only else self.resolve(argv[0])
        if found is None:
            res = CmdResult(argv=argv, rc=None, missing=True)
            self.log.append(res)
            return res
        exe, via_host = found
        env = dict(os.environ)
        env["LC_ALL"] = "C"  # stable, parseable output
        if via_host:
            chroot = self._local("chroot") or "/usr/sbin/chroot"
            cmd = [chroot, self.host_root, exe] + argv[1:]
            env["PATH"] = HOST_ENV_PATH
        else:
            cmd = [exe] + argv[1:]
        t0 = time.monotonic()
        try:
            proc = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=timeout or self.default_timeout,
                env=env,
                check=False,
            )
            res = CmdResult(
                argv=argv,
                rc=proc.returncode,
                stdout=proc.stdout.decode("utf-8", "replace"),
                stderr=proc.stderr.decode("utf-8", "replace"),
                duration_s=time.monotonic() - t0,
                via_host=via_host,
            )
        except subprocess.TimeoutExpired as exc:
            res = CmdResult(
                argv=argv,
                rc=None,
                stdout=(exc.stdout or b"").decode("utf-8", "replace"),
                stderr=(exc.stderr or b"").decode("utf-8", "replace"),
                duration_s=time.monotonic() - t0,
                timed_out=True,
                via_host=via_host,
            )
        except OSError as exc:  # e.g. permission denied executing the binary
            res = CmdResult(argv=argv, rc=None, stderr=str(exc), duration_s=time.monotonic() - t0,
                            via_host=via_host)
        self.log.append(res)
        return res


Answer = Union[Tuple[int, str], Tuple[int, str, str], Callable[[List[str]], Tuple[int, str]]]


@dataclass
class FakeRunner(Runner):
    """Test double: answers commands from ``table`` keyed by the joined argv.

    A key may end with ``*`` to match any argv that starts with the prefix. Binaries
    listed in ``missing`` behave as not installed; any other unmatched command
    returns rc 127.
    """

    table: Dict[str, Answer] = field(default_factory=dict)
    missing: Tuple[str, ...] = ()

    def __post_init__(self) -> None:
        Runner.__init__(self)

    def resolve(self, name: str) -> Optional[Tuple[str, bool]]:
        return None if name in self.missing else (f"/usr/bin/{name}", False)

    def resolve_host(self, name: str) -> Optional[Tuple[str, bool]]:
        return self.resolve(name)

    def run(self, argv: Sequence[str], timeout: Optional[float] = None,
            host_only: bool = False) -> CmdResult:
        argv = [str(a) for a in argv]
        if argv[0] in self.missing:
            res = CmdResult(argv=argv, rc=None, missing=True)
            self.log.append(res)
            return res
        key = " ".join(argv)
        answer = self.table.get(key)
        if answer is None:
            for k, v in self.table.items():
                if k.endswith("*") and key.startswith(k[:-1]):
                    answer = v
                    break
        if answer is None:
            res = CmdResult(argv=argv, rc=127, stderr=f"FakeRunner: no answer for {key!r}")
        else:
            if callable(answer):
                answer = answer(argv)
            rc, out = answer[0], answer[1]
            err = answer[2] if len(answer) > 2 else ""  # type: ignore[misc]
            res = CmdResult(argv=argv, rc=rc, stdout=out, stderr=err)
        self.log.append(res)
        return res
