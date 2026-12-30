---
name: provocative-health-check
description: Check GPU and InfiniBand health with provocative.
when_to_use: >-
  A GPU or InfiniBand problem is suspected or reported (Xid, ECC, row remap, fallen off
  the bus, slow or flapping IB link, port down), before a node returns to service, or when
  asked "is this host healthy".
arguments: >-
  Optional: an IB port to focus on (CA like mlx5_3, netdev like ibp244s0, PCI address,
  or port GUID 0x...). Optional: a time window (default 7d).
user-invocable: true
metadata:
  hermes:
    tags: [provocative, gpu, infiniband, health, triage]
---

# Check GPU and InfiniBand health

## When to Use
- Someone reports a GPU error (Xid, ECC, "row remapping pending"), a missing GPU, slow GPU-to-GPU
  (NVLink) traffic, or an InfiniBand link that is down, slow or flapping.
- Before handing a host back to work after a fix.
- When asked whether a host is healthy.
For collecting files to send to Provocative, use `provocative-support-bundle` afterwards.

## Prerequisites
- Shell on the host itself (not on a jump box). `sudo` rights.
- provocative-cli available one of the ways in ../_shared/reference/cli.md section 1
  (the same text is printed by `provocative guide cli`).
- Read ../_shared/reference/cli.md sections 2 and 3 once: exit codes and the RESULT line.

## How to Run
    sudo provocative doctor
Optional window: `sudo provocative doctor --since 24h`.

## Procedure
1. Run `sudo provocative doctor`. Wait for it to finish (normally under 2 minutes).
2. Read the LAST line. It starts with `RESULT:`. Take the word after `RESULT:`.
   - `OK` or `INFO`: the host is healthy. Go to step 7.
   - `WARN` or `CRIT`: go to step 3.
   - No RESULT line, or exit code 5: STOP. Send the whole output to a human.
3. List every line that starts with `CRIT` or `WARN` (two spaces of indent before it).
   The finding code is in square brackets right after the severity, e.g.
   `CRIT  [GPU-RECOVERY-ACTION] GPU1 SXM8 ...`. The line under it that starts with `->`
   is the action.
4. For each code, find it in REFERENCE.md table 1. Do exactly what the "Agent action" column
   says. Never do the "Human only" actions yourself. The text output is enough: you do not
   need `--json`.
5. If a finding names an InfiniBand port, look closer at that one port:
       sudo provocative ib port <port from the finding, e.g. mlx5_7 or ibp245s0>
   If the problem comes and goes (link-down counters, "flapping"), record it in the
   background for 30 minutes, then go on with step 6:
       nohup sudo provocative ib watch <port> --duration 30m > ~/ib-watch.txt 2>&1 &
   Do NOT wait for it. In your report, say the watch is running and its result will be in
   `~/ib-watch.txt` after 30 minutes. When asked later, read that file: each line is one change
   with a UTC time; the last line `RESULT: WATCH ... changes=N` says how many (`changes=0` = no
   flap seen in those 30 minutes).
6. If a finding is about Xids, list them with times:
       sudo provocative gpu xid
   If a code starts with `GPU-NVLINK-`, or the question is about NVLink, measure for one minute:
       sudo provocative gpu nvlink --sample 60
   Report every row of the second table (links with something to report) and the
   `GPU-NVLINK-CORRECTED-RATE` line. Run it on both servers when asked to compare two.
7. Report to the human, in this order:
   - the RESULT line, word for word;
   - every CRIT and WARN line with its `->` action;
   - the `next=` command from the RESULT line, if any.
   For WARN or CRIT, then follow `provocative-support-bundle`.

## Pitfalls
- Without `sudo` you get `note: not running as root` and exit 4 or fewer checks. Re-run with sudo.
- `[ib] skipped - no InfiniBand ports on this host` is normal on Ethernet-only hosts.
- `IB-NO-UMAD` means switch-side reads were skipped because the `ib_umad` kernel module is not
  loaded. Do NOT run `modprobe` yourself: it changes the host. Mention it to the human.
- Link-down counters stop at 255 ("saturates at 255"): 255 means "255 or more".
- Switch-side counters count since the switch was last cleared, not since boot. Compare two
  runs a few hours apart instead of judging one number.
- `host adapter ... (back-to-back)` in the SWITCH PORT column: that link goes straight to another
  server, with no switch. For the other end, run provocative on that server.
- NVLink corrected errors (`GPU-NVLINK-CORRECTED-RATE`, `GPU-NVLINK-CORRECTED-TOTAL`) are repaired
  errors. NVIDIA publishes no limit for them: report the rate and the comparison with the other
  lanes, and do NOT call the link or the GPU faulty because of them alone.
- `GPU-ECC-UE-LIFETIME` and other INFO lines alone are not a problem.
- Do not run `nvidia-smi -r`, reboot, drain a scheduler, clear counters or reseat anything.
  Those are human decisions, even when a finding's action mentions them.
- Asked to run a GPU stress test (`--dcgm-level 2` or `3`) while jobs run, even "anyway": STOP.
  Run it only after a human confirms the host is drained (no jobs).

## Verification
- You quoted the exact RESULT line.
- Every CRIT/WARN in the output appears in your report with its action.
- You ran no command that changes the host (only provocative, which only reads).
