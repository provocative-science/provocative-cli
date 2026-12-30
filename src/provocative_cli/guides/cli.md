# provocative-cli: how to invoke it (shared reference)

Every skill links here instead of repeating it. Commands are the same whichever way you run it.

## 1. Pick ONE way to run it

| Situation | Prefix to use in place of `provocative` |
|---|---|
| Installed (pipx/pip): `command -v provocative` prints a path | `sudo provocative` (pipx install: `sudo ~/.local/bin/provocative`) |
| Only the file `provocative.pyz` (download: `curl -LO https://github.com/provocative-science/provocative-cli/releases/latest/download/provocative.pyz`) | `sudo python3 provocative.pyz` |
| Docker | `sudo docker run --rm --privileged --network host -v /:/host:ro -v "$HOME":/out ghcr.io/provocative-science/provocative-cli:latest` |
| Podman | the Docker line with `podman` instead of `docker` |
| containerd / nerdctl (Kubernetes nodes) | the Docker line with `nerdctl` instead of `docker` |

`co2` is the same program as `provocative`. Use `sudo`: without root, switch-side InfiniBand
data, optics and most of the kernel log are missing (the report says "needs root"). Inside the
container you are already root.
In the container, the bundle is written to `/out`, which is your home directory on the host.

## 2. Exit codes

| Code | Meaning | What you do |
|---|---|---|
| 0 | healthy, nothing above INFO | report healthy |
| 1 | at least one WARN | follow the finding's action |
| 2 | command-line error | fix the command ONCE; if it fails again, STOP and report |
| 3 | at least one CRIT | follow the finding's action; tell a human |
| 4 | nothing wrong found, but a check could not run | re-run with sudo; if still 4, report what was missing |
| 5 | internal error in provocative-cli | STOP; report the whole output to Provocative |

`bundle` returns the host's health code (often 1 or 3) even though the bundle was written
fine. Judge the bundle by its RESULT line, not by the exit code.

## 3. The RESULT line

The LAST line of every command (text mode) is one line you can parse:

    RESULT: <KIND> key=value key="value with spaces" ...

| KIND | Printed by | Keys |
|---|---|---|
| OK, INFO, WARN, CRIT | `doctor`, `gpu`, `gpu nvlink`, `ib`, `ib port` | `exit` `crit` `warn` `info` `next` |
| OK, INFO, WARN, CRIT | `cpu` | `exit` `crit` `warn` `info` `sockets` `clamped` `hsmp` `limit_sources` `next` |
| XID | `gpu xid` | `exit` `events` `source` |
| WATCH | `ib watch` | `exit` `changes` |
| PLAN | `bundle --plan` | `exit` `items` `gpu` `ib_ports` `next` |
| BUNDLE | `bundle` | `exit` `health` `path` `sha256` `captured` `partial` `missing` `skipped` `next` |
| REVIEW | `bundle --review FILE` | `exit` `path` `captured` `partial` `missing` `skipped` |
| REPORT | `report` | `exit` `health` |
| GUIDE | `guide` | `exit` `name` |

`next` is the exact command to run next, when there is one. Run it as written (with the
prefix from section 1).

## 4. Machine-readable output

Add `--json` to any command for JSON instead of text (no RESULT line then). In text output
each finding line shows its code in square brackets. What each code means and what you may do
about it: `provocative guide health --reference` (table 1). In JSON each finding has
`severity`, `code`, `summary`, `action`.

## 5. It changes nothing

provocative-cli only reads. It never resets GPUs, reboots, loads kernel modules, clears
counters or uploads anything. Do not do those things yourself either unless a human told you to.
`cpu` and `doctor` run a busy loop on ONE CPU per socket for about a second to measure its
clock (`cpu --no-probe` / `doctor --no-cpu-probe` skip it). That is the only load it adds.
