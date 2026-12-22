# Finding codes

Every finding carries a stable code. Severity: **CRIT** = stop using the component and act now;
**WARN** = needs attention, usually a support case; **INFO** = context, no action on its own.

## GPU

| Code | Severity | Meaning | What to do |
|---|---|---|---|
| `GPU-NO-DRIVER` | CRIT | NVIDIA GPUs are on the PCI bus but `nvidia-smi` is missing | Install/load the driver or fix `PATH` |
| `GPU-SMI-FAILED` | CRIT | `nvidia-smi` could not list GPUs | Check the driver is loaded (`lsmod \| grep nvidia`) |
| `GPU-MISSING` | CRIT | Fewer GPUs visible to the driver than on the PCI bus | Bundle + support case |
| `GPU-ROW-REMAP-FAILED` | CRIT | The HBM row-remapping failure flag is set | Stop using the GPU; support case. This is NVIDIA's RMA criterion for row remapping, confirmed by NVIDIA field diagnostics |
| `GPU-RECOVERY-ACTION` | CRIT | The driver asks for a recovery action (Drain and Reset, GPU Reset Required, Node Reboot Required, Drain P2P) | Drain, then do what it asks |
| `GPU-SRAM-THRESHOLD` | CRIT | SRAM uncorrectable-error threshold exceeded | Support case |
| `GPU-ROW-REMAP-PENDING` | WARN | A row remap is waiting for a GPU reset | Drain, then `nvidia-smi -r -i <index>` or reboot |
| `GPU-REMAP-BANKS-EXHAUSTED` | WARN | Some HBM banks have no spare rows left | Support case |
| `GPU-ECC-UE-SINCE-RESET` | WARN | Uncorrectable ECC errors since the last driver load / GPU reset | Check the Xid list for that GPU |
| `GPU-ECC-DISABLED` | WARN | ECC is off | Re-enable (`nvidia-smi -e 1`) and reset |
| `GPU-FABRIC-NOT-READY` | WARN | NVLink fabric state is not Completed/Success | Check `nvidia-fabricmanager` |
| `GPU-NVLINK-DOWN` | CRIT; WARN for cards joined by a bridge, which are compared with the same model in the host | Fewer NVLinks are up than this GPU should have | Check the fabric state and `nvidia-fabricmanager`; bundle + support case |
| `GPU-NVLINK-SLOW` | WARN | A link is slower than the other links of the same GPU model, or than NVIDIA's minimum for the model | Bundle + support case |
| `GPU-NVLINK-STATE` | WARN | A link is in a state that is neither a speed, inactive nor asleep, or its state changed during the sample | Bundle + support case |
| `GPU-NVLINK-RECOVERY-FAILED` | WARN | A link went down and could not be recovered since the counters were last reset | Check the Xid list; bundle + support case |
| `GPU-NVLINK-RECOVERY` | WARN | A link had to retrain after errors | `provocative gpu nvlink --sample 60` while jobs run; support case if it goes on |
| `GPU-NVLINK-ERRORS` | WARN | Errors that error correction did not repair (malformed, dropped or bad packets, effective or symbol errors, link integrity) | As above |
| `GPU-NVLINK-CLIMBING` | WARN; CRIT when it is the failed-recovery counter | An NVLink error counter rose during `--sample` | Bundle + support case |
| `GPU-NVLINK-ASLEEP` | INFO | Links are asleep because a reduced link width is set | `nvidia-smi nvlink -gLWidth` shows it |
| `GPU-NVLINK-RESENT` | INFO | Replay, CRC or PLR retry counters are above zero: data was sent again, none lost | Matters only when it keeps rising |
| `GPU-NVLINK-CORRECTED-RATE` | INFO | With `--sample`: the lane with the most corrected errors per second, next to the other lanes of the host | Context. NVIDIA publishes no limit: not a fault on its own |
| `GPU-NVLINK-CORRECTED-TOTAL` | INFO | A lane has counted far more corrected errors than the host's other lanes | As above; `--sample 60` shows whether it still rises |
| `GPU-NVLINK-COUNTER-RESET`, `GPU-NVLINK-COUNTER-LIMIT` | INFO | The counters were reset (or wrapped) between the two reads, or stand at a value where a counter may stop: no rate | Run the sample again |
| `GPU-NVLINK-NO-COUNTERS` | INFO | This driver does not give NVLink error counters; only state and speed were checked | Context |
| `GPU-ECC-UE-LIFETIME` | INFO | Lifetime count of uncorrectable memory errors and remapped rows | Context |
| `GPU-DRIVER-MISMATCH-LOGGED` | INFO | The kernel logged an NVIDIA driver/library version mismatch in the window | If nvidia-smi fails now: reboot or reload the driver module |
| `GPU-NO-KERNEL-LOG` | INFO | The kernel log could not be read, so Xids were not checked | Re-run with `sudo` |
| `GPU-XID-<n>` | CRIT for 64, 79, 95; WARN for 48 and for Xids whose NVIDIA action is a reset, reboot or support contact; INFO otherwise | Xid `<n>` seen in the window; the finding names NVIDIA's action class from the Xid catalog | Follow the action; a recurring Xid 48 means a support case |

How the NVLink codes are graded: link counts and minimum speeds are NVIDIA's
([health validation](https://docs.nvidia.com/health-validation/reference/checks/nvlink)); recovery and
packet errors "should be 0" in the health watch of NVIDIA DCGM. "Far above the other lanes" means at
least 10 times the 99th percentile of the host's other lanes, and at least 10 per second (rate) or
10,000 (total). That rule only decides which lanes are named; it is not an error limit.

## InfiniBand

| Code | Severity | Meaning |
|---|---|---|
| `IB-PORT-DOWN` | CRIT | Port not ACTIVE. Physical state *Polling* means no signal from the far end (cable, transceiver or switch port) |
| `IB-PORT-NO-SM` | CRIT | Physical link up but the port stays INIT/ARMED: no subnet manager is activating it (check the fabric's SM) |
| `IB-PORT-DEGRADED` | WARN | Port runs at a different speed/width from the host's other ports of the same adapter model |
| `IB-LINK-DOWNED` | WARN (INFO when most rails show the same count of 1-2: link training at boot) | The host port's link-down counter is non-zero (it saturates at 255) |
| `IB-LINK-ERROR-RECOVERY` | WARN | The link retrained after errors |
| `IB-ERRORS-<COUNTER>` | INFO | Non-zero `symbol_error`, `port_rcv_errors`, `local_link_integrity_errors` or `excessive_buffer_overrun_errors` |
| `IB-KERNEL-LINK-EVENTS` | INFO | Link-related kernel messages for this port, with first/last timestamps |
| `IB-NO-UMAD` | INFO | Switch-side reads skipped: the `ib_umad` kernel module is not loaded (`sudo modprobe ib_umad`; a host change) |
| `IB-PEER-UNKNOWN` | INFO | The switch port at the far end could not be identified (usually: not root, or `infiniband-diags` missing) |
| `IB-PEER-LINK-DOWNED-COUNTER`, `IB-PEER-LINK-ERROR-RECOVERY-COUNTER` | WARN, or INFO when the host's own counter is 0 | The same counters, read from the switch port at the far end. They run since the switch last cleared them, so reboots add to them: with no host-side events they are history, not a live fault |
| `IB-PEER-SYMBOL-ERROR-COUNTER`, `IB-PEER-PORT-RCV-ERRORS`, `IB-PEER-LOCAL-LINK-INTEGRITY-ERRORS` | INFO | Switch-side error counters |
| `IB-HOST-*` / `IB-PEER-*` optics, from `mlxlink` on the host side / switch side: | | |
| `…-MLXLINK-RECOMMENDATION` | WARN | `mlxlink` reports an issue and recommends an action |
| `…-LINK-DOWN-COUNTER` (`IB-HOST-LINK-DOWN-COUNTER`, `IB-PEER-LINK-DOWN-COUNTER`) | WARN (switch side: INFO when the host's own counter is 0) | PHY link-down counter non-zero |
| `…-EFFECTIVE-ERRORS` | WARN | Errors left after FEC (these reach the application as retransmits) |
| `…-RX-POWER-LOW` | CRIT | Receive power below the transceiver's alarm threshold |
| `…-RX-POWER-MARGINAL` | WARN | Receive power within 1 dB of the alarm threshold |
| `…-RX-LANE-SPREAD` | INFO | More than 3 dB between the strongest and weakest lane |
| `…-MODULE-HOT` | WARN | Transceiver within 5 °C of its temperature limit |

Switch-side counters run since the switch last cleared them, which can be long before the host
booted; compare them over time (`provocative ib port <id>` twice, a few hours apart) rather
than reading one value as a rate.
