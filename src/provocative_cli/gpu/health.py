"""GPU checks: turn nvidia-smi state and Xid history into findings.

The rules quote NVIDIA's published guidance where it exists:

* RMA eligibility is decided by NVIDIA's field diagnostic; for row remapping the
  criterion is the *row-remapping failure* flag
  (docs.nvidia.com/deploy/a100-gpu-mem-error-mgmt/rma-policy-thresholds-for-row-remapping.html).
* A pending row remap needs a GPU reset (or reboot) to take effect.
* Xid 48 (DBE): "If this condition persists or recurs, CONTACT_SUPPORT" (NVIDIA Xid catalog).
"""

from __future__ import annotations

from typing import Dict, List, Optional

from ..logs import KernelLog
from ..model import CheckResult, Finding, Severity, Status
from ..runner import Runner
from . import smi, xid

CRIT_XIDS = {64: "row-remapping failure", 79: "GPU has fallen off the bus", 95: "uncontained memory error"}
WARN_ACTIONS = {"CONTACT_SUPPORT", "RESET_GPU", "RESTART_BM", "WORKFLOW_XID_DBE", "WORKFLOW_XID_171",
                "REPORT_ISSUE", "XID_154"}


def count_pci_gpus(runner: Runner) -> Optional[int]:
    """NVIDIA display/3D controllers on the PCI bus (what *should* be visible)."""
    res = runner.run(["lspci", "-n", "-d", "10de:"])
    if not res.ok:
        return None
    n = 0
    for line in res.stdout.splitlines():
        parts = line.split()
        # "f4:00.0 0302: 10de:2901 (rev a1)"
        if len(parts) >= 2 and parts[1].rstrip(":") in ("0300", "0302"):
            n += 1
    return n


def no_driver(check_name: str, runner: Runner) -> Optional[CheckResult]:
    """The result of a GPU check on a host without nvidia-smi; None when nvidia-smi is there."""
    if runner.has("nvidia-smi"):
        return None
    pci = count_pci_gpus(runner)
    if pci:
        return CheckResult(
            check_name,
            Status.UNAVAILABLE,
            [Finding(Severity.CRIT, "GPU-NO-DRIVER", "gpu",
                     f"{pci} NVIDIA GPU(s) on the PCI bus but nvidia-smi is not installed or not on PATH",
                     "Install/load the NVIDIA driver, or run provocative with the driver's PATH.")],
            {"pci_gpus": pci},
        )
    return CheckResult(check_name, Status.SKIPPED, note="no NVIDIA GPUs or driver found")


def smi_failed(errors: List[str]) -> Finding:
    return Finding(Severity.CRIT, "GPU-SMI-FAILED", "gpu",
                   "nvidia-smi could not list GPUs: " + "; ".join(errors),
                   "Check that the NVIDIA driver is loaded (lsmod | grep nvidia).")


def fabric_findings(g: smi.Gpu) -> List[Finding]:
    if not g.fabric_state or (g.fabric_state.lower() == "completed"
                              and (g.fabric_status or "success").lower() == "success"):
        return []
    who = g.label()
    return [Finding(
        Severity.WARN, "GPU-FABRIC-NOT-READY", who,
        f"{who}: NVLink fabric state '{g.fabric_state}', status '{g.fabric_status}'",
        "Check nvidia-fabricmanager (systemctl status nvidia-fabricmanager) and its log.",
        {"gpu_index": g.index, "bus_id": g.bus_id, "serial": g.serial, "module_id": g.module_id,
         "fabric_state": g.fabric_state, "fabric_status": g.fabric_status})]


def check(runner: Runner, klog: Optional[KernelLog], keep_process_names: bool = False,
          boot_iso: Optional[str] = None) -> CheckResult:
    """boot_iso: when the host last booted (UTC, ISO); Xids older than that are history."""
    early = no_driver("gpu", runner)
    if early is not None:
        return early

    res = smi.collect(runner)
    findings: List[Finding] = []
    data: Dict[str, object] = {"driver": res.driver, "errors": res.errors}
    if not res.gpus:
        findings.append(smi_failed(res.errors))
        return CheckResult("gpu", Status.RAN, findings, data)

    pci_count = count_pci_gpus(runner)
    data["pci_gpus"] = pci_count
    if pci_count is not None and pci_count > len(res.gpus):
        findings.append(Finding(
            Severity.CRIT, "GPU-MISSING", "gpu",
            f"{pci_count} NVIDIA GPUs on the PCI bus but nvidia-smi sees {len(res.gpus)}",
            "A GPU is not usable by the driver. Collect a bundle and contact your provider.",
            {"pci": pci_count, "nvidia_smi": len(res.gpus)}))

    for g in res.gpus:
        findings.extend(_gpu_findings(g))

    events: List[xid.XidEvent] = []
    if klog is not None:
        events = xid.parse(klog.lines, res.gpus, keep_process_names=keep_process_names)
        findings.extend(_xid_findings(events, klog, boot_iso))
        data["kernel_log_source"] = klog.source
        data["kernel_log_since"] = klog.since.strftime("%Y-%m-%dT%H:%M:%SZ")
    data["gpus"] = [g.to_dict() for g in res.gpus]
    data["xid_summary"] = xid.summarize(events)
    data["xid_events"] = [e.to_dict() for e in events]
    data["raw_q"] = res.raw_q
    return CheckResult("gpu", Status.RAN, findings, data)


def _gpu_findings(g: smi.Gpu) -> List[Finding]:
    f: List[Finding] = []
    ev = {"gpu_index": g.index, "bus_id": g.bus_id, "serial": g.serial, "module_id": g.module_id}
    who = g.label()

    if g.remap_failure:
        f.append(Finding(
            Severity.CRIT, "GPU-ROW-REMAP-FAILED", who,
            f"{who}: row-remapping failure flag is set (serial {g.serial})",
            "Stop using this GPU and contact your provider. NVIDIA's RMA criterion for row "
            "remapping is this flag, validated by NVIDIA field diagnostics.",
            dict(ev, remap_uncorrectable=g.remap_uncorrectable)))
    if g.recovery_action and g.recovery_action.lower() != "none":
        f.append(Finding(
            Severity.CRIT, "GPU-RECOVERY-ACTION", who,
            f"{who}: driver requests recovery action '{g.recovery_action}'",
            "Drain work from this GPU and perform the requested action (GPU reset or reboot) "
            "before scheduling new jobs.",
            dict(ev, recovery_action=g.recovery_action)))
    if g.remap_pending:
        f.append(Finding(
            Severity.WARN, "GPU-ROW-REMAP-PENDING", who,
            f"{who}: a row remap is pending (serial {g.serial})",
            "Drain this GPU, then reset it (nvidia-smi -r -i <index>) or reboot: the remap only "
            "takes effect after a reset.",
            dict(ev, remap_uncorrectable=g.remap_uncorrectable, remap_correctable=g.remap_correctable)))
    if g.sram_threshold_exceeded:
        f.append(Finding(
            Severity.CRIT, "GPU-SRAM-THRESHOLD", who,
            f"{who}: SRAM uncorrectable-error threshold exceeded",
            "Contact your provider (NVIDIA Xid catalog: SRAM threshold exceeded -> CONTACT_SUPPORT).", ev))
    none_banks = g.bank_histogram.get("none")
    if none_banks:
        f.append(Finding(
            Severity.WARN, "GPU-REMAP-BANKS-EXHAUSTED", who,
            f"{who}: {none_banks} HBM bank(s) have no spare rows left",
            "A further uncorrectable error in those banks cannot be remapped. Contact your provider.",
            dict(ev, histogram=g.bank_histogram)))
    unc = g.dram_uncorrectable_aggregate if g.dram_uncorrectable_aggregate is not None \
        else g.ecc_uncorrected_aggregate
    if unc:
        f.append(Finding(
            Severity.INFO, "GPU-ECC-UE-LIFETIME", who,
            f"{who}: {unc} uncorrectable memory error(s) over the GPU's lifetime "
            f"({g.ecc_corrected_aggregate} correctable); {g.remap_uncorrectable} row(s) remapped",
            "Context only, unless combined with a recent Xid 48 or a pending remap.",
            dict(ev, ecc_uncorrected_aggregate=g.ecc_uncorrected_aggregate,
                 dram_uncorrectable_aggregate=g.dram_uncorrectable_aggregate,
                 ecc_corrected_aggregate=g.ecc_corrected_aggregate,
                 remap_uncorrectable=g.remap_uncorrectable, histogram=g.bank_histogram)))
    if g.ecc_uncorrected_volatile:
        f.append(Finding(
            Severity.WARN, "GPU-ECC-UE-SINCE-RESET", who,
            f"{who}: {g.ecc_uncorrected_volatile} uncorrectable ECC error(s) since the last driver "
            "load / GPU reset",
            "Check the Xid list for this GPU and follow its recovery action.",
            dict(ev, ecc_uncorrected_volatile=g.ecc_uncorrected_volatile)))
    if g.ecc_mode and g.ecc_mode.lower() != "enabled":
        f.append(Finding(Severity.WARN, "GPU-ECC-DISABLED", who, f"{who}: ECC mode is {g.ecc_mode}",
                         "Re-enable ECC (nvidia-smi -e 1) and reset the GPU.", ev))
    f.extend(fabric_findings(g))
    return f


def _xid_findings(events: List[xid.XidEvent], klog: KernelLog,
                  boot_iso: Optional[str] = None) -> List[Finding]:
    f: List[Finding] = []
    since = klog.since.strftime("%Y-%m-%d %H:%MZ")
    for row in xid.summarize(events):
        before_boot = bool(boot_iso and row["last"] and row["last"] < boot_iso)
        code = row["xid"]
        who = (f"GPU{row['gpu_index']}" + (f" SXM{row['module_id']}" if row["module_id"] is not None else "")
               if row["gpu_index"] is not None else f"PCI {row['pci']}")
        summary = (f"{who}: Xid {code} ({row['name']}) x{row['count']} since {since}, "
                   f"last {row['last'] or 'unknown time'}")
        if code == 154 and row.get("last_message"):
            summary += f": {row['last_message']}"
        action = row["nvidia_action"]
        hint = xid.ACTION_TEXT.get(action, action or "see NVIDIA's Xid catalog")
        if code in CRIT_XIDS:
            sev = Severity.CRIT
        elif code == 48:
            days = {e.ts[:10] for e in events if e.xid == 48 and e.pci == row["pci"] and e.ts}
            sev = Severity.WARN
            if len(days) >= 2:
                summary += f"; recurring on {len(days)} different days"
                hint = ("recurring uncorrectable memory errors: NVIDIA's catalog says to contact "
                        "support when Xid 48 persists or recurs. Collect a bundle and contact your provider.")
        elif action in WARN_ACTIONS:
            sev = Severity.WARN
        else:
            sev = Severity.INFO
        if before_boot:
            summary += f" (all before the last reboot at {boot_iso})"
            if code == 154:  # the reset/reboot it asked for has happened
                sev, hint = Severity.INFO, "the requested reset/reboot has happened since"
        f.append(Finding(sev, f"GPU-XID-{code}", who, summary, f"NVIDIA action {action}: {hint}",
                         dict(row, before_last_boot=before_boot)))
    mism = [ln for ln in klog.lines if "NVRM: API mismatch" in ln.text
            or "Driver/library version mismatch" in ln.text]
    if mism:
        last = max((ln.iso() for ln in mism if ln.ts), default="unknown time")
        f.append(Finding(Severity.INFO, "GPU-DRIVER-MISMATCH-LOGGED", "gpu",
                         f"NVIDIA driver/library version mismatch logged {len(mism)} time(s) since {since}, "
                         f"last {last}",
                         "Usually a driver update without a reboot: nvidia-smi and CUDA fail until the "
                         "loaded kernel module matches the libraries (reboot, or reload the module).",
                         {"count": len(mism), "last": last}))
    if klog.source == "none":
        f.append(Finding(Severity.INFO, "GPU-NO-KERNEL-LOG", "gpu",
                         "kernel log not readable, so Xid history was not checked: " + klog.note,
                         "Re-run with sudo."))
    return f
