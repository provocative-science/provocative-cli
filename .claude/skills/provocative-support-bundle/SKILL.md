---
name: provocative-support-bundle
description: Make, check and hand over a support bundle.
when_to_use: >-
  Provocative (or a customer's own team) asks for a support bundle, a health check found
  WARN or CRIT, or a GPU / InfiniBand problem must be escalated with evidence.
arguments: >-
  Optional: output directory (default your home directory, `~`). Optional: where to send the file (ask the
  human if not given).
user-invocable: true
metadata:
  hermes:
    tags: [provocative, support, bundle, gpu, infiniband]
---

# Make a support bundle

## When to Use
- Provocative support asked for a bundle from a host.
- `provocative-health-check` ended with WARN or CRIT.
- Your own automation must attach evidence to a ticket.

## Prerequisites
- Shell on the affected host. `sudo` rights.
- provocative-cli available one of the ways in ../_shared/reference/cli.md section 1
  (the same text is printed by `provocative guide cli`).
- Know where the file goes (Slack channel, ticket, email). If nobody said: ask before sending.

## How to Run
    sudo provocative bundle -o ~
Container: use the container prefix from ../_shared/reference/cli.md section 1 and `bundle -o /out`.

## Procedure
1. See what will be collected on this host:
       sudo provocative bundle --plan
   Last line: `RESULT: PLAN exit=0 items=...`. Lines marked `MISSING:` name a tool that is not
   installed. Do NOT install anything unless a human allows it: the bundle works without it.
2. Make the bundle:
       sudo provocative bundle -o ~
   It takes 20 seconds to 3 minutes. Do not interrupt it.
3. Read the LAST line. It must start with `RESULT: BUNDLE`. Copy the value of `path=`.
   - No `RESULT: BUNDLE` line: STOP and send the whole output to a human.
   - The exit code (1 or 3) is the host's health, not a failure of the bundle.
4. Check the file:
       provocative bundle --review <path>
   Last line must be `RESULT: REVIEW exit=0 ...`. Above it is the capture report:
   `CAPTURED`, `PARTIAL`, `MISSING` and `SKIPPED` lines, each `MISSING` with a reason after `->`.
5. If any `MISSING` reason says `needs root`, go back to step 2 with sudo.
   Every other `MISSING` reason (`not installed`, `printed nothing`, `ib_umad`, ...) is fine:
   leave it. Support sees the reasons too.
6. Make the message text:
       sudo provocative report --bundle <path>
   Use every line ABOVE the `RESULT:` line as the message, including the `Bundle:` line with
   its sha256. Do not edit the numbers.
7. Send the message and the file where the human said. Nowhere else. The tool's own line
   "send the file to Provocative support" is a reminder, not a destination: if the human named
   no place, ask, or hand the path to the human.
8. Tell the human: the `path=`, the `sha256=`, the counts (`captured=`, `missing=`), and where
   you sent it.

## Pitfalls
- `PARTIAL  logs/kernel.txt` with "the journal starts at ..., after the window start": the host's
  journal was rotated; kernel messages older than that date are gone. Report the date; do not
  re-run with a longer `--since` (it cannot bring them back).
- Inside a container the file is in `/out`, which is the host directory you mounted (cli.md §1
  mounts your home directory). Look for `provocative-bundle-*.tar.gz` there.
- `note: the host's filesystem is not mounted` means the container was started without
  `-v /:/host:ro`: re-run with the full line.
- Do not add `--bug-report` (slow, large) or `--dcgm-level` unless a human asked. Never use
  `--dcgm-level 2` or `3` on a host that runs jobs, even if asked to do it anyway: it loads
  every GPU. STOP and ask a human to confirm the host is drained first.
- Do not add `--keep-process-names` or `--full-kernel-log` unless a human asked: they add
  customer-confidential data.
- The file is readable only by its owner (mode 600) and is handed to the owner of the output
  directory. Write it to your home directory (`-o ~`), not `/tmp`: in `/tmp` it stays root-owned
  and step 4 then needs sudo. Keep mode 600 until sent.
- Do not unpack, edit or rename the bundle: its sha256 is checked.

## Verification
- `provocative bundle --review <path>` ends with `RESULT: REVIEW exit=0`.
- `sha256sum <path>` equals the `sha256=` in the RESULT line.
- The human knows where the file went.
