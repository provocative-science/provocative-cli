# provocative-cli

Health checks and support bundles for GPU servers hosted by Provocative.

Run it on your server when something looks wrong with a GPU or an InfiniBand link. It tells
you what it found in plain terms, what to do next, and packs everything our engineers need
into one file, so a support case starts with evidence instead of questions. It only reads:
it never resets, reboots, loads modules, clears counters or uploads anything.

```
$ sudo provocative doctor
[gpu] ran
  GPU  SXM  BUS               SERIAL         TEMP  UE(life)  CE(life)  REMAP-UE  PENDING  FAILED  RECOVERY
  ---  ---  ----------------  -------------  ----  --------  --------  --------  -------  ------  ---------------
  0    1    00000000:1B:00.0  1650000000001  34    0         12        0         no       no      -
  1    8    00000000:F4:00.0  1650000000008  33    3         677       2         yes      no      Drain and Reset

  CRIT  [GPU-RECOVERY-ACTION] GPU1 SXM8 (00000000:F4:00.0): driver requests recovery action 'Drain and Reset'
        -> Drain work from this GPU and perform the requested action (GPU reset or reboot) before scheduling new jobs.
  WARN  [GPU-ROW-REMAP-PENDING] GPU1 SXM8 (00000000:F4:00.0): a row remap is pending (serial 1650000000008)
  WARN  [GPU-XID-48] GPU1 SXM8: Xid 48 (Double Bit ECC Error) x2 since 2026-11-20 12:00Z, last 2026-11-27T08:43:03Z; recurring on 2 different days
  ...
[nvlink] ran
  GPU  SXM  SERIAL         LINKS UP  SPEED    FABRIC     WORST COUNTER
  ---  ---  -------------  --------  -------  ---------  ---------------------------------------------
  0    1    1650000000001  18/18     50 GB/s  Completed  link 1 lane 1: 2,210 corrected raw errors
  1    8    1650000000008  18/18     50 GB/s  Completed  link 1 lane 0: 3,305 corrected raw errors
  OK    nothing to report
[ib] ran
  PORT                 PORT GUID           STATE          RATE                 DOWNED  SWITCH PORT (far end)
  mlx5_0/1 (ibp28s0)   0x0002c90300a00001  ACTIVE/LinkUp  400 Gb/sec (4X NDR)  0       Quantum-2 Mellanox Technologies LID 2 port 1 (cage 1 receptacle 1) downed=0
  mlx5_7/1 (ibp245s0)  0x0002c90300a0117c  ACTIVE/LinkUp  400 Gb/sec (4X NDR)  255     Quantum-2 Mellanox Technologies LID 2 port 22 (cage 11 receptacle 2) downed=255

  WARN  [IB-LINK-DOWNED] mlx5_7/1 (ibp245s0): link went down 255 time(s) since the counters were last cleared (counter saturates at 255; the real number may be higher)
  WARN  [IB-PEER-MLXLINK-RECOMMENDATION] mlx5_7/1 (ibp245s0) (switch side): mlxlink recommends: Bad signal integrity: check the cable and connectors
  ...
result: CRIT  - run `sudo provocative bundle` and send the file to your provider
RESULT: CRIT exit=3 crit=1 warn=13 info=5 next="sudo provocative bundle"
```

(Example from the test fixtures; serials and GUIDs are made up.) The command is installed twice,
as `provocative` and as the short alias `co2`.

## Install

Pick one. All three run the same code.

**Single file (quickest).** Python 3.8 or newer, nothing else:

```bash
curl -LO https://github.com/provocative-science/provocative-cli/releases/latest/download/provocative.pyz
sudo python3 provocative.pyz doctor
```

**Container (nothing to install on the host).** Docker, Podman or containerd's `nerdctl`:

```bash
sudo docker run --rm --privileged --network host \
  -v /:/host:ro -v "$HOME":/out \
  ghcr.io/provocative-science/provocative-cli:latest bundle -o /out
```

The bundle lands in your home directory. Why the flags: `--privileged` lets the diagnostics
read PCI config space, InfiniBand management devices and the kernel log; `--network host` makes
the report show the host's address (the name comes from the host's `/etc/hostname`); `-v /:/host:ro` gives
**read-only** access to the host's files, so the host's own `nvidia-smi`, NVIDIA MFT and
journal are used when the image lacks them. Nothing on the host is changed. GPU injection
(`--gpus all`, `--device nvidia.com/gpu=all`) is optional and not needed. With Podman or
nerdctl, replace `docker` in the line above. The image is signed; verify it with
`cosign verify ghcr.io/provocative-science/provocative-cli:latest --certificate-identity-regexp
'https://github.com/provocative-science/provocative-cli/' --certificate-oidc-issuer
https://token.actions.githubusercontent.com`.

**pipx / pip** (Python 3.8 or newer, no dependencies):

```bash
pipx install git+https://github.com/provocative-science/provocative-cli
sudo ~/.local/bin/provocative doctor
```

Optional host tools it uses when present: the NVIDIA driver (`nvidia-smi`), `infiniband-diags`,
NVIDIA MFT (`mlxlink`) or `mstflint` (`mstlink`), DCGM (`dcgmi`), `ipmitool`. The container
image includes the open-source ones. A missing tool only means that item is marked missing.

## Commands

| Command | What it does |
|---|---|
| `provocative doctor` | Every check, one summary. Start here. (Also what plain `provocative` runs.) |
| `provocative gpu` | Per-GPU table: serial, SXM slot, ECC, row remapping, recovery action, NVLink fabric state. |
| `provocative gpu xid` | Xid events from the kernel log, mapped to GPU index, SXM slot and serial. |
| `provocative gpu nvlink` | NVLink per GPU: links up / expected, speed, fabric state, worst counter; then each link with something to report (`--all`: every link). `--sample SECONDS` (1 to 300) reads the counters twice and shows how fast each link and lane counts. See [below](#compare-nvlink-health). |
| `provocative ib` | Every InfiniBand port: state, speed, counters, optics, and the switch port at the far end. |
| `provocative ib port <id>` | One port in depth; `<id>` = CA (`mlx5_7`), netdev (`ibp245s0`), PCI address or port GUID. |
| `provocative ib watch [<id>]` | One timestamped line per link change: leave it running to catch intermittent flaps. |
| `provocative cpu` | Per CPU socket: the clock one busy CPU really runs at, the OS frequency policy, temperature and, on AMD with the `amd_hsmp` driver loaded, the CPU's own limit and its source (PROCHOT, VRHOT, power limit, an agent's cap). Runs a ~1 s busy loop on one CPU per socket (`--no-probe` to skip). |
| `provocative bundle --plan` | Shows what a bundle will capture on this host, and what is unavailable, before collecting. |
| `provocative bundle` | Collects everything into `provocative-bundle-<host>-<time>.tar.gz` and prints the capture report. |
| `provocative bundle --review FILE` | Shows a bundle's capture report and file list again, without unpacking it. |
| `provocative report` | A short summary to paste into Slack or email; `--bundle FILE` adds the file's checksum. |
| `provocative guide` | Step-by-step guides for scripts and AI agents (`health`, `bundle`, `cpu`, `cli`). |

Common options: `--json`, `--since 24h|7d|2w` (kernel-log window, default 7d), `--no-color`,
`--keep-process-names`, `--host-root DIR` (set automatically in the container).

## Compare NVLink health

`provocative gpu nvlink` puts on one screen what `nvidia-smi nvlink --status` and
`--errorcounters` spread over thousands of lines, so two servers can be compared side by side:

```
$ sudo provocative gpu nvlink --sample 60
[nvlink] ran - counters read twice, 60 s apart
  GPU  SXM  SERIAL         LINKS UP  SPEED    FABRIC     WORST COUNTER
  ---  ---  -------------  --------  -------  ---------  ----------------------------------------------------
  0    1    1650000000001  18/18     50 GB/s  Completed  link 0 lane 0: 9,151,020 corrected raw errors, 512/s
  1    8    1650000000008  17/18     50 GB/s  Completed  link 5: 3 recoveries

  GPU  SXM  LINK  STATE     RECOVERED  FAILED  ERRORS  RESENT  CORRECTED                         CORRECTED NOW
  ---  ---  ----  --------  ---------  ------  ------  ------  --------------------------------  --------------------------
  0    1    0     50 GB/s   0          0       0       0       lane 0: 9,151,020, lane 1: 2,457  lane 0: 512/s, lane 1: 0/s
  1    8    5     50 GB/s   3          0       0       0       lane 0: 830, lane 1: 90           lane 0: 0.5/s, lane 1: 0/s
  1    8    11    inactive  0          0       0       0       lane 0: 14,400, lane 1: 4,030     lane 0: 0/s, lane 1: 0/s

  CRIT  [GPU-NVLINK-DOWN] GPU1 SXM8 (00000000:F4:00.0): 17 of 18 NVLinks up (down: link 11)
  WARN  [GPU-NVLINK-CLIMBING] GPU1 SXM8 (00000000:F4:00.0): NVLink error counters rose during the 60 s sample: link 5 ...
  INFO  [GPU-NVLINK-CORRECTED-RATE] corrected raw errors during the 60 s sample: highest GPU0 SXM1 link 0 lane 0 at 512/s; next highest 1.0/s, median 0/s over the 72 lanes of this host. ...
```

* **RECOVERED, FAILED, ERRORS** should be 0. **RESENT** (replay, CRC, PLR retries) means that data
  was sent again and nothing was lost; it matters when it keeps rising.
* **CORRECTED** counts bits that error correction repaired: raw errors per lane, or FEC bins per link
  on drivers that do not report lanes. Some are normal and the spread between lanes is wide.
  **NVIDIA publishes no limit for them**, so the tool reports the rate and how it compares with the
  other lanes of the same host, always as INFO. On its own it is not a fault.
* The expected number of links comes from the GPU model for HGX boards (18 on H100, H200, B200 and
  B300; 12 on A100 SXM). Cards joined by a bridge are compared with the same model in the same host.
* `doctor` includes this check without the sample (it takes about a second).

## Before you send a bundle: what it captures

`provocative bundle --plan` lists every item for *this* host, whether it is available, and the
exact command behind it:

```
What `provocative bundle` will capture on this host

  GPUs found: yes    InfiniBand ports: 2    running as root: yes

  FILE                              AVAILABLE   WHAT (COMMAND)
  system/dmidecode.txt              yes         system, board, chassis and BIOS identity (serial numbers)
                                                  $ dmidecode -t system -t baseboard -t chassis -t bios
  gpu/nvidia-smi-topo.txt           yes         GPU / NIC / CPU affinity matrix
                                                  $ nvidia-smi topo -m
  gpu/dcgmi-discovery.txt           MISSING: NVIDIA DCGM (datacenter-gpu-manager)   GPUs as DCGM sees them
  ...
  Always included (built from the checks):
    report.json                    everything `provocative doctor --json` reports
    gpu/nvidia-smi-q.txt           full `nvidia-smi -q`, with process names removed
    ib/peer-<port>-*.txt           per IB port: the switch port at the far end, read in-band
    logs/kernel.txt                kernel-log lines about GPUs, InfiniBand, PCIe and machine checks
    ...
  Never included: process names (unless --keep-process-names), environment variables,
  user files, shell history, network configuration, unrelated kernel-log lines.
```

After collecting, `provocative bundle` prints the **capture report**: every item as `CAPTURED`,
`PARTIAL` (some output, then the command failed or timed out), `MISSING` (with the reason and
what to install or whether to use sudo) or `SKIPPED` (not applicable on this host). A failing
item never stops the bundle. The same report is stored inside it (`CAPTURE_REPORT.txt`,
`capture.json`) and `provocative bundle --review FILE` shows it again:

```
Capture report
  bundle  /home/me/provocative-bundle-gpu-host-01-20261127T184256Z.tar.gz  (15.2 KB)
  sha256  7750dbaf0a94bd61417fe03a21e6b0f2622b506dcdc37a2af42ec859f8e2a53e
  36 captured, 0 partial, 4 missing, 4 not applicable

  MISSING   gpu/dcgmi-discovery.txt                 GPUs as DCGM sees them
                                                    -> dcgmi not installed (NVIDIA DCGM (datacenter-gpu-manager))
  MISSING   ib/ofed_info.txt                        OFED/DOCA driver version
                                                    -> ofed_info not installed (MLNX_OFED / DOCA-OFED)
  CAPTURED  gpu/nvidia-smi-q.txt          3.8 KB    full nvidia-smi -q (process names removed)
  CAPTURED  ib/peer-mlx5_7_1_ibp245s0-perfquery.txt  841 B  mlx5_7/1 (ibp245s0): switch port at the far end (in-band): perfquery
  ...
  SKIPPED   gpu/fabricmanager-status.txt            NVIDIA Fabric Manager service (NVSwitch systems)
                                                    -> service not installed (normal on GPUs without NVSwitch)
```

The bundle is written with mode 0600 and handed to the owner of the output directory. Nothing
is uploaded: you decide where it goes. `--bug-report` adds NVIDIA's own `nvidia-bug-report.sh`,
which gathers much more (including process lists): read NVIDIA's documentation before sending it.
`--dcgm-level 2` or `3` loads every GPU for minutes: drained hosts only.

### Privacy

Process names are removed from `nvidia-smi -q` and from Xid kernel messages (they can reveal
job or model names; `--keep-process-names` keeps them). Only kernel-log lines about GPUs,
InfiniBand, PCIe and machine checks are included (`--full-kernel-log` includes everything). No
environment variables, shell history, user files or network configuration are read.

## For scripts and AI agents

Every command's last line is machine-readable, e.g.
`RESULT: BUNDLE exit=3 health=CRIT path=/home/me/provocative-bundle-...tar.gz sha256=... captured=36 partial=0 missing=4 skipped=4 next="provocative report --bundle ..."`.
`--json` gives the full structure. Step-by-step guides written for small models (numbered
steps, STOP rules, a table from every finding to the allowed action) ship inside the tool:
`provocative guide health`, `provocative guide bundle`, `provocative guide cli`. The same
guides are Claude Code / Hermes skills in [.claude/skills](.claude/skills); see [AGENTS.md](AGENTS.md).

## Exit codes

| Code | Meaning |
|---|---|
| 0 | healthy: nothing above INFO |
| 1 | at least one WARN finding |
| 2 | command-line error |
| 3 | at least one CRIT finding |
| 4 | nothing wrong found, but a check could not run (missing tool or permission) |
| 5 | internal error in provocative-cli (please tell us) |

`bundle` returns the host's health code; the bundle itself is fine when its RESULT line is
`RESULT: BUNDLE`. Finding codes (`GPU-ROW-REMAP-PENDING`, `IB-LINK-DOWNED`, ...) are listed in
[docs/findings.md](docs/findings.md).

## Images and releases

| Image | Who | Tags |
|---|---|---|
| `ghcr.io/provocative-science/provocative-cli-internal` | Provocative only | every `main` commit (`sha-…`, `main`) and every release tag |
| `ghcr.io/provocative-science/provocative-cli` | customers | a release tag (`vX.Y.Z`, `latest`) after it is validated on real GPU hosts |

A release is promoted to the customer image only with a validation record
([docs/validation/](docs/validation/)) and an approval; the promoted image is the internal one,
copied by digest and signed (keyless cosign).

## License

Free to use: you may install, copy and run provocative-cli on any systems you operate,
including in your own automation and internal container images, and share the bundles it
produces. Modifying or redistributing it is not permitted. See [LICENSE](LICENSE).

## For developers

```bash
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
make test        # unit tests (no GPU needed)
make lint        # ruff
make zipapp      # dist/provocative.pyz
docker build -t local/provocative-cli:dev .
PROVOCATIVE_IMAGE=local/provocative-cli:dev .venv/bin/pytest -m container   # the image, incl. a simulated GPU/IB host
```

Design rules: stdlib only; every external command goes through `runner.Runner` (argv lists,
no shell, timeouts, recorded in the manifest; in the container the host's binaries run through
`chroot`); read-only on the host; unit tests use `runner.FakeRunner` and fixtures. CI
definitions and how to activate them: [ci/README.md](ci/README.md). [CHANGELOG.md](CHANGELOG.md).
