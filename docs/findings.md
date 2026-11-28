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
| `GPU-ECC-UE-LIFETIME` | INFO | Lifetime count of uncorrectable memory errors and remapped rows | Context |
| `GPU-DRIVER-MISMATCH-LOGGED` | INFO | The kernel logged an NVIDIA driver/library version mismatch in the window | If nvidia-smi fails now: reboot or reload the driver module |
| `GPU-NO-KERNEL-LOG` | INFO | The kernel log could not be read, so Xids were not checked | Re-run with `sudo` |
| `GPU-XID-<n>` | CRIT for 64, 79, 95; WARN for 48 and for Xids whose NVIDIA action is a reset, reboot or support contact; INFO otherwise | Xid `<n>` seen in the window; the finding names NVIDIA's action class from the Xid catalog | Follow the action; a recurring Xid 48 means a support case |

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
