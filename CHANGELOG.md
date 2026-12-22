# Changelog

## Unreleased

* **`provocative gpu nvlink`** and an `nvlink` check in `doctor`, `bundle` and `report`: per GPU the
  links up / expected, speed, fabric state and worst counter; per link the recoveries, errors, resent
  data and corrected errors per lane, for links with something to report (`--all`: every link).
  `--sample SECONDS` (1 to 300) reads the counters twice and reports rates per link and lane. New
  findings `GPU-NVLINK-*` (docs/findings.md). Corrected errors have no limit from NVIDIA: they are
  compared with the other lanes of the host and are never more than INFO. `doctor` does not sample;
  `doctor --skip-gpu` leaves the check out.

## 0.3.3 — 2026-11-29

* Kernel-log coverage: the report (`host.kernel_log.coverage`, `journal_first`) and the bundle's
  `logs/kernel.txt` header say how far back the journal reaches (`journalctl --utc --list-boots`).
  When the journal starts after the window start, `logs/kernel.txt` is PARTIAL with the date:
  older kernel messages were rotated out, so an empty stretch there is not a quiet kernel.
* Bundle: `system/journal-boots.txt` (the boots the journal still holds, first and last entry, UTC).

## 0.3.2 — 2026-11-29

* `cpu`: on AMD EPYC 9005 (family 1Ah, models 00h-0Fh) with a kernel older than 6.9, the HSMP
  driver cannot talk to the CPU (its message register moved; Linux 6.9 learned it), and
  `modprobe amd_hsmp` fails with "Connection timed out" / "Is HSMP disabled in BIOS ?" whatever
  the BIOS says. The check now says so (`hsmp=no-old-kernel` in the RESULT line), no longer
  suggests loading the driver there, and points to the bundle. The guide no longer reads that
  timeout as "disabled in the BIOS" on every CPU.

## 0.3.1 — 2026-11-28

* `cpu`: without the busy-loop probe (`cpu --no-probe`, `doctor --no-cpu-probe`, or a socket the
  probe could not reach) a lightly loaded socket at the governor's lowest step was reported as
  `CPU-SOCKET-CLOCK-CLAMPED` next to a busy socket. Samples from CPUs that merely happened to be
  running now count only when far below the lowest clock the OS can request (75%); the
  "under half of the fastest socket" comparison uses probe measurements only.

## 0.3.0 — 2026-11-28

* **`provocative cpu`** and a `cpu` check in `doctor`: per socket, the measured clock of one busy
  CPU (a ~1 s busy loop per socket; `cpu --no-probe`, `doctor --no-cpu-probe`), the cpufreq policy,
  temperature, and on AMD with `amd_hsmp` loaded the CPU's own frequency limit and its source
  (PROCHOT, VRHOT, PPT/TDC, APML/HSMP agent, ...), read over `/dev/hsmp` opened read-only (the
  kernel refuses every SET message on such a file). New findings `CPU-SOCKET-CLOCK-CLAMPED`,
  `CPU-PROCHOT-ACTIVE`, `CPU-FREQ-LIMIT-SOURCE`, `CPU-POLICY-DIFFERS` and INFO codes; guide
  `provocative guide cpu` (skill `provocative-cpu-clock`). `doctor --skip-cpu` leaves it out.
* **Bundle**: `cpu/lscpu.txt`, `cpu/dmidecode-processor.txt` (root) and
  `cpu/interrupts-thermal-mce.txt` (the CPU header and the THR/TRM/MCE/MCP/DFR rows of
  `/proc/interrupts`); `report.json` carries the new `cpu` check.

## 0.2.1 — 2026-11-28

* First release built by CI: the container image is published (internal image per commit; the
  customer image `ghcr.io/provocative-science/provocative-cli` by approved promotion).
* Docs: single-file download first; container image status. No code changes from 0.2.0.

## 0.2.0 — 2026-11-27

* **Container image** (`Dockerfile`): Debian trixie + infiniband-diags, rdma-core 56, mstflint 4.31
  (`mstlink`), pciutils, dmidecode, ipmitool. Runs with the host mounted read-only at `/host`
  (`--host-root`, `$PROVOCATIVE_HOST_ROOT`); host tools the image lacks (`nvidia-smi`, MFT,
  `journalctl`, `dpkg-query`) run through `chroot`. Warns when the host is not mounted.
* **Capture ledger**: `bundle --plan` (what will be captured, availability, commands),
  per-item `captured / partial / missing / skipped` with reasons, `CAPTURE_REPORT.txt` +
  `capture.json` in the bundle, `bundle --review FILE`. A failing item never stops the bundle.
  More items: packages, in-band SEL, PCIe tree, AER counters, nvidia-smi CSVs, persistenced,
  DCGM discovery, ibv_devinfo, rdma link, sminfo, `--fabric` (iblinkinfo).
* **Agents**: every text command ends with a `RESULT:` line; `provocative guide` prints two
  Hermes-format skills (health check, support bundle) and the CLI reference, also in
  `.claude/skills/`; `AGENTS.md`; contract tests keep them in step with the code.
* Fixes found on real hosts: `provocative.pyz` always exited 0 (zipapp drops the return value);
  `mstlink` fallback when MFT is absent; colour codes stripped from mlxlink/mstlink output;
  `ib_umad` not loaded is detected and reported once instead of failing per port; GeForce
  serial `0` is not a serial; in-band SEL uses `sel list` (elist timed out); service status
  inside the container is explained, and skipped when the unit is not installed.
* More fixes from real B200 / B300 / HDR hosts: switch-side link-down counts are INFO when the
  host itself saw none (old reboots); the same small `link_downed` on most rails is boot-time
  link training (INFO); port speeds are compared only within the same adapter model;
  back-to-back (switchless) links are identified and the far host adapter's counters read;
  Xids from before the last reboot are marked, and a satisfied Xid 154 reboot request is INFO;
  ports physically up but stuck in INIT are reported as "no subnet manager"; container
  recipes no longer use `--uts host` (nerdctl rejects it).
* New findings: `GPU-DRIVER-MISMATCH-LOGGED`, `IB-NO-UMAD`, `IB-PORT-NO-SM`.
* License: proprietary, free to use (LICENSE).
* CI/CD: `ci.yml`, `release.yml`, `promote.yml` (internal image on every main commit,
  customer image only by validated, approved promotion) — parked in `ci/` until activated.

## 0.1.0 — 2026-11-27

First release.

* `doctor`, `gpu`, `gpu xid`, `ib`, `ib port`, `ib watch`, `bundle`, `report`; `co2` alias.
* GPU: nvidia-smi CSV + `-q` parsing (ECC, row remapping incl. bank histogram, recovery action,
  NVLink fabric state, HGX module id), Xid history mapped to GPU/SXM slot/serial with NVIDIA's
  Xid-catalog action class, missing-GPU detection against the PCI bus.
* InfiniBand: sysfs inventory and counters, `mlxlink` optics/BER on the host side, and the
  switch port at the far end of each link via in-band `smpquery`/`perfquery`/`mlxlink`
  (works on unmanaged switches), `ib watch` flap recorder.
* Bundle with manifest (commands, exit codes, sha256), process names and unrelated kernel-log
  lines removed by default.
