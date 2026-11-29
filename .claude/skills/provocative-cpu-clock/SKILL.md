---
name: provocative-cpu-clock
description: Measure each CPU socket's clock and find what limits it.
when_to_use: >-
  A host or job is slow and the CPUs may be throttled: "socket 0 runs at 600 MHz", one socket
  much slower than the other, `doctor` reported CPU-SOCKET-CLOCK-CLAMPED, or someone asks
  whether a CPU is being held down by PROCHOT, a voltage regulator or a power limit.
arguments: >-
  None. Optional: --no-probe (do not run the ~1 s busy loop per socket).
user-invocable: true
metadata:
  hermes:
    tags: [provocative, cpu, throttle, prochot, hsmp, triage]
---

# Measure CPU clocks per socket and find the limit

## When to Use
- One CPU socket (or all of them) runs far below its normal clock under load.
- `provocative doctor` printed `CPU-SOCKET-CLOCK-CLAMPED` or `CPU-PROCHOT-ACTIVE`.
- Before anyone reboots a host for "slow CPUs": a reboot can clear the evidence of why.

## Prerequisites
- Shell on the host itself, with `sudo` rights.
- provocative-cli available one of the ways in ../_shared/reference/cli.md section 1.
- Read ../_shared/reference/cli.md sections 2 and 3 once: exit codes and the RESULT line.

## How to Run
    sudo provocative cpu
It takes about 2 seconds. It runs a short busy loop on ONE CPU of each socket (about 1 s) so
that the clock can be measured; nothing else is loaded and nothing is changed.

## Procedure
1. Run `sudo provocative cpu`.
2. Read the LAST line. It starts with `RESULT:`. Take the word after `RESULT:`.
   - `OK` or `INFO`: every socket ran at a normal clock. Go to step 6.
   - `WARN` or `CRIT`: go to step 3.
   - Exit code 5 or no RESULT line: STOP. Send the whole output to a human.
3. Read the table above the findings. One row per socket: `SOCKET`, `CPUS`, `MEASURED` (the
   clock one busy CPU of that socket actually ran at), `OS POLICY`, `TEMP`, `CPU LIMIT (source)`,
   `PROCHOT`, `POWER/LIMIT`.
4. In the RESULT line look at `clamped=` and `hsmp=`.
   - `clamped=none`: no socket is held down. Handle any other WARN line with REFERENCE.md table 1.
   - `clamped=` followed by socket numbers (e.g. `clamped=0`) and `hsmp=yes`: the
     `CPU LIMIT (source)` column of that
     socket names the cause. Find it in REFERENCE.md table 2. Go to step 6.
   - `clamped=` followed by socket numbers and `hsmp=no-old-kernel`: this kernel is too old to read
     the limit on this CPU (AMD EPYC 9005 needs Linux 6.9 or newer). Do NOT ask to load `amd_hsmp`:
     it fails whatever the BIOS says. Report the `CPU-HSMP-UNAVAILABLE` line and go to step 6.
   - `clamped=` followed by socket numbers and `hsmp=no`: the CPU's own report could not be read,
     because the `amd_hsmp`
     kernel driver is not loaded. The line ends with
     `next="a human loads amd_hsmp (sudo modprobe amd_hsmp), then: sudo provocative cpu"`.
     STOP here. Tell the human, word for word:
     "Socket <N> is clamped to <MEASURED> MHz. To see why, the amd_hsmp driver must be loaded
     (`sudo modprobe amd_hsmp`; loading it changes no setting). May I load it?"
     Do NOT run `modprobe` yourself, even though the finding's action mentions it. Wait for the
     answer; run nothing else meanwhile. Only after the human says yes: run
     `sudo modprobe amd_hsmp`, then `sudo provocative cpu` again, and go back to step 2.
     If `modprobe` prints `Connection timed out`, report it word for word with the CPU model
     (`lscpu`): on AMD EPYC 9005 with a kernel older than 6.9 the kernel is the cause, not the BIOS.
     If the human says no: go to step 6 without a limit source.
5. Do not reboot, power-cycle, reset the BMC or change BIOS settings. A restart may clear the
   very limit you are trying to explain. Those are human decisions (REFERENCE.md table 2).
6. Report to the human, in this order:
   - the RESULT line, word for word;
   - the table rows, word for word;
   - every CRIT and WARN line with its `->` action;
   - for a clamped socket: its limit source and what REFERENCE.md table 2 says about it.
   For WARN or CRIT, then make a support bundle: `sudo provocative bundle` (the steps are in skill
   `provocative-support-bundle`; `provocative guide bundle` prints it).

## Pitfalls
- `MEASURED` is one busy CPU per socket. An idle CPU may report the clock the OS asked for, not
  the real one; that is why the tool makes one CPU busy for a second.
- `CPU LIMIT` equal to the socket's top clock with source `OPN Max` is normal: that is the CPU
  model's own maximum. `PPT Limit` on a fully loaded socket is also normal (power budget).
- `CPU-CLOCK-UNMEASURED` (INFO): the kernel did not report a measured clock (some drivers only
  report the requested one). Say so; do not guess the clock.
- Inside a container, run it with `--privileged` (as in cli.md) so it sees the CPUs; `/dev/hsmp`
  is visible only when the host has the driver loaded.
- Intel CPUs: the clock and policy are measured, but there is no limit source (HSMP is AMD's).
- `--no-probe` skips the busy loop; then idle sockets show `-` under MEASURED.

## Verification
- You quoted the RESULT line and the socket rows exactly.
- You did not load a kernel module without a human's yes.
- You did not reboot, power-cycle or change any setting.
