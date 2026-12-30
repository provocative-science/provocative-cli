# provocative-health-check: reference

## Table 1. Finding codes: what an agent may do

Agent action: what you do now. Human only: never do it yourself; tell a human.

| Code | Severity | Agent action | Human only |
|---|---|---|---|
| `GPU-ROW-REMAP-FAILED` | CRIT | Make a bundle; report the GPU serial | Stop jobs on that GPU; vendor RMA case |
| `GPU-RECOVERY-ACTION` | CRIT | Report the requested action word for word | Drain, then GPU reset or reboot |
| `GPU-MISSING` | CRIT | Make a bundle | Reboot / reseat / vendor case |
| `GPU-NO-DRIVER` | CRIT | Report; check `lsmod \| grep nvidia` | Install or load the driver |
| `GPU-SMI-FAILED` | CRIT | Report the error text | Driver repair |
| `GPU-SRAM-THRESHOLD` | CRIT | Make a bundle | Vendor case |
| `GPU-ROW-REMAP-PENDING` | WARN | Report which GPU | Drain, then GPU reset or reboot |
| `GPU-REMAP-BANKS-EXHAUSTED` | WARN | Make a bundle | Vendor case |
| `GPU-ECC-UE-SINCE-RESET` | WARN | Run `sudo provocative gpu xid` | Follow the Xid's action |
| `GPU-ECC-DISABLED` | WARN | Report | Re-enable ECC and reset |
| `GPU-FABRIC-NOT-READY` | WARN | Make a bundle | Restart Fabric Manager |
| `GPU-NVLINK-DOWN` | CRIT (WARN: cards joined by a bridge) | Make a bundle; report the GPU serial and link numbers | Restart Fabric Manager; GPU reset or reboot; vendor case |
| `GPU-NVLINK-RECOVERY-FAILED` | WARN | Run `sudo provocative gpu xid`; make a bundle | Vendor case |
| `GPU-NVLINK-RECOVERY`, `GPU-NVLINK-ERRORS` | WARN | Run `sudo provocative gpu nvlink --sample 60`; make a bundle | Vendor case if it keeps rising |
| `GPU-NVLINK-CLIMBING` | WARN (CRIT: failed recoveries) | Make a bundle; report the GPU serial, link and rate | Drain; vendor case |
| `GPU-NVLINK-SLOW`, `GPU-NVLINK-STATE` | WARN | Make a bundle; report the GPU serial and link numbers | Vendor case |
| `GPU-NVLINK-CORRECTED-RATE`, `GPU-NVLINK-CORRECTED-TOTAL` | INFO | Report the lane, its rate and the comparison. Not a fault on its own: NVIDIA publishes no limit | - |
| `GPU-XID-<n>` | CRIT/WARN/INFO | Run `sudo provocative gpu xid`; report times | Act on NVIDIA's action class |
| `CPU-SOCKET-CLOCK-CLAMPED`, `CPU-PROCHOT-ACTIVE`, `CPU-FREQ-LIMIT-SOURCE` | CRIT/WARN | Follow skill `provocative-cpu-clock` (`sudo provocative cpu`) | Load `amd_hsmp`; any restart |
| `CPU-POLICY-DIFFERS` | WARN | Report both sockets' governor and max | Find the tool that set it |
| `IB-PORT-DOWN` | CRIT | Make a bundle; report the port GUID | Cable / transceiver / switch work |
| `IB-PORT-NO-SM` | CRIT | Report; make a bundle | Start or fix the fabric's subnet manager |
| `IB-PORT-DEGRADED` | WARN | `ib port <port>`; make a bundle | Cable / transceiver work |
| `IB-LINK-DOWNED`, `IB-LINK-ERROR-RECOVERY` | WARN | `ib watch <port> --duration 30m`; bundle | Physical service |
| `IB-PEER-LINK-DOWNED-COUNTER`, `IB-PEER-LINK-ERROR-RECOVERY-COUNTER` | WARN (INFO when the host itself saw none: old reboots) | WARN: same as above (switch side). INFO: nothing | Physical service |
| `IB-HOST-RX-POWER-LOW`, `IB-PEER-RX-POWER-LOW` | CRIT | Make a bundle | Clean or replace fibre/optic |
| `IB-HOST-RX-POWER-MARGINAL`, `IB-PEER-RX-POWER-MARGINAL` | WARN | Make a bundle | Clean or replace fibre/optic |
| `IB-HOST-MLXLINK-RECOMMENDATION`, `IB-PEER-MLXLINK-RECOMMENDATION` | WARN | Quote the recommendation; make a bundle | Follow it (cable/connector work) |
| `IB-HOST-LINK-DOWN-COUNTER`, `IB-PEER-LINK-DOWN-COUNTER` | WARN (peer: INFO when the host saw none) | WARN: `ib watch <port> --duration 30m`; bundle | Physical service |
| `IB-HOST-EFFECTIVE-ERRORS`, `IB-PEER-EFFECTIVE-ERRORS` | WARN | Make a bundle | Physical service |
| `IB-HOST-MODULE-HOT`, `IB-PEER-MODULE-HOT` | WARN | Make a bundle | Check airflow / transceiver |
| `IB-NO-UMAD` | INFO | Mention it | `sudo modprobe ib_umad` |
| any other `INFO` | INFO | Nothing | - |

## Table 2. Messages you may see and what to do

| Message (start of line) | Meaning | Do |
|---|---|---|
| `note: not running as root` | Partial data | Re-run with `sudo` |
| `note: the host's filesystem is not mounted at` | Container without `-v /:/host:ro` | Re-run with the full container line (cli.md §1) |
| `no IB port matches` | Wrong port name | Run `sudo provocative ib` and copy a name from the PORT column |
| `[nvlink] ran - no link is up: normal for cards without an NVLink bridge` | NVLink is not in use | Nothing for PCIe cards; for SXM boards (HGX) report it |
| `[nvlink] unavailable - no sample:` | The counters could not be read twice, so there are no rates | Run it once more; then report the message |
| `provocative-cli internal error` | Bug (exit 5) | STOP; send the output to Provocative |
| `not installed` | A helper tool is missing | Continue; mention it. Do not install software unless a human allows |
| `needs root` | Not run as root | Re-run with sudo |
| `kernel log not readable` | Logs need root | Re-run with sudo |

## Table 3. Examples

1. "GPU 3 shows Xid 48 again." → `sudo provocative doctor`; finding `GPU-XID-48 ... recurring on 2
   different days` → `sudo provocative gpu xid` → report times + `-> contact support` action →
   follow provocative-support-bundle. Do not reset the GPU.
2. "Is ibp244s0 flapping?" → `sudo provocative ib port ibp244s0`; look for `IB-LINK-DOWNED` and the
   switch-port line; then `sudo provocative ib watch ibp244s0 --duration 30m`; report `changes=`.
3. "NVLink on this server is slower than on the other one." → `sudo provocative gpu nvlink --sample 60`
   on both; compare LINKS UP, SPEED and WORST COUNTER row by row. One lane at 700/s while the median
   is near 0 → report that lane and both numbers, and say that NVIDIA gives no limit; a link that is
   down, or a `GPU-NVLINK-CLIMBING` line → follow provocative-support-bundle.
4. "Run the full DCGM stress now" on a host with jobs → STOP: `--dcgm-level 2` or `3` loads every
   GPU. Ask a human to drain the host first.
