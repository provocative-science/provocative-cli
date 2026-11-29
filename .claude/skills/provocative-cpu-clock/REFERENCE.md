# provocative-cpu-clock: reference

## Table 1. Finding codes

Agent action: what you do now. Human only: never do it yourself; tell a human.

| Code | Severity | Agent action | Human only |
|---|---|---|---|
| `CPU-SOCKET-CLOCK-CLAMPED` | CRIT | Report the socket row; follow the procedure step 4 | Load `amd_hsmp`; decide any restart |
| `CPU-PROCHOT-ACTIVE` | CRIT | Report; make a bundle | Board / BMC / power supply investigation |
| `CPU-FREQ-LIMIT-SOURCE` | CRIT (VRHOT) / WARN | Look the source up in table 2; report | As table 2 says |
| `CPU-POLICY-DIFFERS` | WARN | Report both sockets' governor and max | Find the tool that set it (cpupower, tuned) |
| `CPU-BIOS-FREQ-LIMIT` | INFO | Report | Check BIOS power settings |
| `CPU-CLOCK-UNMEASURED` | INFO | Report that the clock could not be measured | - |
| `CPU-HSMP-UNAVAILABLE` | INFO | Procedure step 4 (ask before `modprobe`) | Load `amd_hsmp` |

## Table 2. CPU limit sources (AMD HSMP, `CPU LIMIT (source)` column)

The CPU reports the frequency limit it is enforcing and every reason for it. Several can be
listed at once. Names are AMD's (E-SMI library). "Usual next step" is for the people who run the
server (you, or your hosting provider); an agent only reports it. Any restart is their decision.

| Source | Meaning | Usual next step (human) |
|---|---|---|
| `OPN Max` | The CPU model's own maximum. Normal. | None |
| `PPT Limit` | Socket power budget reached. Normal under full load; not normal at light load. | Check BIOS/BMC power limits |
| `TDC Limit (CPU rail)` | Current limit of the core voltage rail reached | Same as PPT; vendor if at light load |
| `cHTC-Active` | Thermal control: the CPU is hot | Check cooling, fans, heatsink contact |
| `PROCHOT` | The board asserts "processor hot" to this socket (voltage regulator, power supply, BMC) | Hosting provider: BMC logs and sensors; vendor case; possibly a full AC power cycle |
| `VRHOT(Voltage Regulator Hot)` | This socket's voltage regulator reports hot or a fault | Hosting provider: vendor case (board / regulator); possibly a full AC power cycle |
| `Reliability Limit` | The CPU limits itself to protect its lifetime | Vendor case |
| `APML Agent` | The management controller (BMC) set a limit over APML | BMC power-capping settings; vendor |
| `HSMP Agent` | Software on this host set a limit over HSMP (e.g. `e_smi_tool`) | Find what set it and undo it there (a reboot would also clear it: a human decision) |
| `TDC Limit (VDD_MEM_S3 rail)` | Memory rail current limit | Vendor |
| `SOC and DIMM Power Limit` | SoC / memory power budget | BIOS power settings; vendor |
| `bit N` | A source this tool has no name for | Report the number |

## Table 3. Messages

| Output | Meaning | Do |
|---|---|---|
| `/dev/hsmp not present: the amd_hsmp kernel driver is not loaded` | HSMP driver not loaded | Procedure step 4 |
| `is older than Linux 6.9, whose amd_hsmp driver added AMD EPYC 9005` | This kernel cannot read HSMP on this CPU | Report it; a newer kernel (Ubuntu 24.04: HWE) is the host owner's decision |
| `cannot open /dev/hsmp read-only` | Permission or driver problem | Re-run with sudo; else report |
| `HSMP protocol version unreadable` | The driver is loaded but the CPU did not answer | Report; HSMP may be disabled in the BIOS |
| `not supported by this CPU/driver (EINVAL)` next to one value | That one value is not available on this CPU | Ignore that value; use the others |
| `no CPU of this socket is usable here` | A container's cpuset excludes that socket | Run on the host, or with all CPUs |
| `[cpu] skipped` | No CPU information under /sys | Run on the host (or mount /sys) |
