"""Command line: `provocative` (alias `co2`)."""

from __future__ import annotations

import argparse
import datetime as dt
import os
import sys
import tarfile
from typing import List, Optional

from . import __version__, bundle, doctor, logs, render, ticket
from .gpu.nvlink import MAX_SAMPLE_S
from .ib import sysfs as ib_sysfs
from .ib import watch as ib_watch
from .model import (
    EXIT_CRIT,
    EXIT_INCOMPLETE,
    EXIT_INTERNAL,
    EXIT_OK,
    EXIT_USAGE,
    EXIT_WARN,
    CheckResult,
    Report,
    Status,
    exit_code_for,
)
from .runner import Runner

EPILOG = """\
exit codes:
  0  healthy (nothing above INFO)
  1  at least one WARN finding
  2  command-line error
  3  at least one CRIT finding
  4  nothing wrong found, but a check could not run (missing tool or permission)
  5  internal error in provocative-cli

Most checks work as a normal user; reading switch-side InfiniBand counters, mlxlink
optics and the full kernel log needs root:   sudo provocative doctor
"""


def _add_common(parser: argparse.ArgumentParser, top: bool) -> None:
    """Options accepted before or after the subcommand.

    On subcommands the defaults are SUPPRESS so that a value given before the
    subcommand (``provocative --json doctor``) is not reset by the subparser.
    """
    def d(value: object) -> object:
        return value if top else argparse.SUPPRESS

    parser.add_argument("--json", action="store_true", default=d(False), help="machine-readable output")
    parser.add_argument("--no-color", action="store_true", default=d(False), help="disable colours")
    parser.add_argument("--since", default=d("7d"), metavar="DURATION",
                        help="kernel-log window, e.g. 24h, 7d, 2w (default: 7d)")
    parser.add_argument("--keep-process-names", action="store_true", default=d(False),
                        help="keep process names in Xid messages (removed by default)")
    parser.add_argument("--host-root", default=d(os.environ.get("PROVOCATIVE_HOST_ROOT", "/")),
                        metavar="DIR",
                        help="where the host's / is mounted when running in a container "
                             "(default: $PROVOCATIVE_HOST_ROOT or /)")
    parser.add_argument("--prefer-host-tools", action="store_true", default=d(False),
                        help="in a container, use the host's tools before the image's own")
    parser.add_argument("--sysfs-root", default=d("/sys"), help=argparse.SUPPRESS)


def _sample_seconds(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        value = 0.0
    if not 1 <= value <= MAX_SAMPLE_S:
        raise argparse.ArgumentTypeError(f"{text!r}: give a number of seconds from 1 to {MAX_SAMPLE_S}")
    return value


def _parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    _add_common(common, top=False)

    p = argparse.ArgumentParser(
        prog="provocative",
        description="Health checks and support bundles for GPU servers hosted by Provocative.",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_common(p, top=True)
    p.add_argument("--version", action="version", version=f"provocative-cli {__version__}")
    sub = p.add_subparsers(dest="command", metavar="COMMAND")

    d = sub.add_parser("doctor", parents=[common], help="run every check and summarise (start here)")
    d.add_argument("--skip-gpu", action="store_true")
    d.add_argument("--skip-ib", action="store_true")
    d.add_argument("--no-peer", action="store_true", help="do not query the switch port at the far end")
    d.add_argument("--no-mlxlink", action="store_true", help="do not run mlxlink (optics/BER)")
    d.add_argument("--skip-cpu", action="store_true")
    d.add_argument("--no-cpu-probe", action="store_true",
                   help="do not run the ~1 s busy loop per CPU socket that measures its clock")

    c = sub.add_parser("cpu", parents=[common],
                       help="per-socket CPU clock, OS policy, temperature and "
                            "(AMD) the CPU's own limit source")
    c.add_argument("--no-probe", action="store_true",
                   help="do not run the ~1 s busy loop per socket (then only CPUs already busy are measured)")

    g = sub.add_parser("gpu", parents=[common], help="GPU state, memory errors and Xid history")
    gsub = g.add_subparsers(dest="gpu_command", metavar="SUBCOMMAND")
    gsub.add_parser("status", parents=[common], help="per-GPU table and findings (default)")
    gsub.add_parser("xid", parents=[common], help="Xid events from the kernel log, newest last")
    gnv = gsub.add_parser("nvlink", parents=[common],
                          help="NVLink per GPU and link: links up, speed, error counters")
    gnv.add_argument("--sample", type=_sample_seconds, metavar="SECONDS",
                     help="read the counters twice, this many seconds apart, and show how fast each link "
                          f"and lane counts (1 to {MAX_SAMPLE_S}; default: read once)")
    gnv.add_argument("--all", action="store_true", dest="all_links",
                     help="list every link, not only those with something to report")

    i = sub.add_parser("ib", parents=[common], help="InfiniBand ports, counters and the far-end switch port")
    isub = i.add_subparsers(dest="ib_command", metavar="SUBCOMMAND")
    ist = isub.add_parser("status", parents=[common], help="all IB ports (default)")
    ist.add_argument("--no-peer", action="store_true")
    ist.add_argument("--no-mlxlink", action="store_true")
    ipt = isub.add_parser("port", parents=[common],
                          help="one port in depth, incl. the switch side "
                               "(select by CA, netdev, PCI address or GUID)")
    ipt.add_argument("selector", help="e.g. mlx5_3, ibp244s0, 0000:f4:00.0 or 0x0002c90300a0117c")
    ipt.add_argument("--no-mlxlink", action="store_true")
    iw = isub.add_parser("watch", parents=[common],
                         help="timestamp every link state / counter change (find intermittent flaps)")
    iw.add_argument("selector", nargs="?", help="limit to one port (default: all IB ports)")
    iw.add_argument("--interval", type=float, default=5.0, help="seconds between polls (default 5)")
    iw.add_argument("--duration", default="1h", help="how long to watch, e.g. 30m, 12h (default 1h)")

    b = sub.add_parser("bundle", parents=[common],
                       help="collect everything support needs into one .tar.gz (see --plan)")
    b.add_argument("-o", "--output", help="output file or directory "
                   "(default: ./provocative-bundle-<host>-<time>.tar.gz)")
    b.add_argument("--plan", action="store_true",
                   help="only show what would be captured on this host, then exit")
    b.add_argument("--review", metavar="FILE",
                   help="show the capture report and file list of an existing bundle, then exit")
    b.add_argument("--full-kernel-log", action="store_true",
                   help="include the whole kernel log, not only GPU/IB/PCIe/MCE lines")
    b.add_argument("--fabric", action="store_true",
                   help="also capture every link of the InfiniBand fabric (iblinkinfo)")
    b.add_argument("--dcgm-level", type=int, choices=(1, 2, 3),
                   help="also run `dcgmi diag -r N` (2 and 3 load every GPU: drain the host first)")
    b.add_argument("--bug-report", action="store_true",
                   help="also run nvidia-bug-report.sh (several minutes, large)")
    b.add_argument("--no-peer", action="store_true")

    r = sub.add_parser("report", parents=[common],
                       help="print a paste-ready summary for a support message")
    r.add_argument("--bundle", help="bundle file to mention (with its sha256)")

    gd = sub.add_parser("guide", help="print the step-by-step guides for agents and scripts")
    gd.add_argument("name", nargs="?", choices=sorted(GUIDES), help="which guide (default: list them)")
    gd.add_argument("--reference", action="store_true", help="also print the guide's reference tables")

    sub.add_parser("version", help="print the version")
    return p


GUIDES = {
    "health": ("health-check.md", "health-check-reference.md", "check GPU and InfiniBand health"),
    "bundle": ("support-bundle.md", "support-bundle-reference.md",
               "make, check and hand over a support bundle"),
    "cli": ("cli.md", None, "how to invoke provocative, exit codes, the RESULT line"),
    "cpu": ("cpu-clock.md", "cpu-clock-reference.md", "a CPU socket running slow: measure it and find why"),
}


def cmd_guide(args: argparse.Namespace, runner: Runner) -> int:
    import pkgutil

    if not args.name:
        print("Guides (print one with `provocative guide <name>`):")
        for name, (_, _, what) in sorted(GUIDES.items()):
            print(f"  {name:<8} {what}")
        print(result_line("GUIDE", exit=EXIT_OK, name="list"))
        return EXIT_OK
    main_file, ref_file, _ = GUIDES[args.name]
    for f in [main_file] + ([ref_file] if args.reference and ref_file else []):
        data = pkgutil.get_data("provocative_cli", f"guides/{f}")
        sys.stdout.write((data or b"").decode("utf-8"))
        sys.stdout.write("\n")
    print(result_line("GUIDE", exit=EXIT_OK, name=args.name))
    return EXIT_OK


def result_line(kind: str, **fields: object) -> str:
    """The last line of every text-mode command, for scripts and agents:
    RESULT: <KIND> key=value ... (values with spaces are double-quoted)."""
    parts = [f"RESULT: {kind}"]
    for k, v in fields.items():
        if v is None:
            continue
        v = str(v)
        parts.append(f'{k}="{v}"' if (" " in v or not v) else f"{k}={v}")
    return " ".join(parts)


def _health_result(report: Report, rc: int) -> str:
    sev = {"CRIT": 0, "WARN": 0, "INFO": 0}
    for f in report.findings:
        if f.severity.name in sev:
            sev[f.severity.name] += 1
    nxt = "sudo provocative bundle" if rc in (EXIT_WARN, EXIT_CRIT) else (
        "sudo provocative doctor" if rc == EXIT_INCOMPLETE else None)
    return result_line(report.worst.name, exit=rc, crit=sev["CRIT"], warn=sev["WARN"], info=sev["INFO"],
                       next=nxt)


def _window(args: argparse.Namespace) -> dt.timedelta:
    return logs.parse_duration(args.since)


def _opts(args: argparse.Namespace, **kw: object) -> doctor.Options:
    o = doctor.Options(
        window=_window(args),
        keep_process_names=args.keep_process_names,
        sysfs_root=args.sysfs_root,
        root=args.host_root,
    )
    for k, v in kw.items():
        setattr(o, k, v)
    return o


def _emit(report: Report, args: argparse.Namespace) -> int:
    rc = exit_code_for(report.checks)
    if args.json:
        render.dump_json(report.to_dict())
    else:
        render.report_text(report, sys.stdout, color=render.use_color(sys.stdout, args.no_color))
        print(_health_result(report, rc))
    return rc


def _only(report: Report, name: str) -> Report:
    report.checks = [c for c in report.checks if c.name == name]
    return report


def cmd_doctor(args: argparse.Namespace, runner: Runner) -> int:
    rep = doctor.run(runner, _opts(args, gpu=not args.skip_gpu, ib=not args.skip_ib,
                                   peer=not args.no_peer, mlxlink=not args.no_mlxlink,
                                   cpu=not args.skip_cpu, cpu_probe=not args.no_cpu_probe))
    return _emit(rep, args)


def cmd_gpu(args: argparse.Namespace, runner: Runner) -> int:
    if getattr(args, "gpu_command", None) == "nvlink":
        if args.sample and not args.json:
            print(f"Reading the NVLink counters now and again in {args.sample:g} seconds...", file=sys.stderr)
        rep = doctor.run(runner, _opts(args, gpu=False, ib=False, cpu=False, nvlink=True,
                                       nvlink_sample_s=args.sample, nvlink_all=args.all_links))
        return _emit(_only(rep, "nvlink"), args)
    rep = doctor.run(runner, _opts(args, nvlink=False, ib=False, cpu=False))
    gpu = rep.check("gpu")
    if getattr(args, "gpu_command", None) == "xid":
        events = (gpu.data.get("xid_events") if gpu else None) or []
        if args.json:
            render.dump_json({"since": gpu.data.get("kernel_log_since") if gpu else None,
                              "events": events})
        else:
            klog = rep.host.get("kernel_log", {})
            print(f"Xid events since {gpu.data.get('kernel_log_since') if gpu else '?'} "
                  f"(kernel log: {klog.get('source')}{' - ' + klog['note'] if klog.get('note') else ''})")
            if not events:
                print("  none")
            for e in events:
                slot = f" SXM{e['module_id']}" if e.get("module_id") is not None else ""
                gpu_id = f"GPU{e['gpu_index']}{slot}" if e.get("gpu_index") is not None else f"PCI {e['pci']}"
                print(f"  {e['ts'] or '?'}  {gpu_id:<12} Xid {e['xid']:<4} {e['message'][:160]}")
            print(result_line("XID", exit=exit_code_for(rep.checks), events=len(events),
                              source=klog.get("source")))
        return exit_code_for(rep.checks)
    return _emit(_only(rep, "gpu"), args)


def cmd_cpu(args: argparse.Namespace, runner: Runner) -> int:
    rep = doctor.run(runner, _opts(args, gpu=False, ib=False, cpu_probe=not args.no_probe))
    rep = _only(rep, "cpu")
    rc = exit_code_for(rep.checks)
    if args.json:
        render.dump_json(rep.to_dict())
        return rc
    render.report_text(rep, sys.stdout, color=render.use_color(sys.stdout, args.no_color))
    print(cpu_result(rep, rc))
    return rc


def cpu_result(report: Report, rc: int) -> str:
    cpu = report.check("cpu")
    data = cpu.data if cpu else {}
    hs = data.get("hsmp") or {}
    clamped = [str(f.evidence.get("socket")) for f in report.findings if f.code == "CPU-SOCKET-CLOCK-CLAMPED"]
    sources = ";".join(
        f"{h['socket']}:{','.join(h.get('freq_limit_sources') or []) or 'none'}"
        for h in hs.get("sockets", []) if "freq_limit_mhz" in h) or None
    sev = {"CRIT": 0, "WARN": 0, "INFO": 0}
    for f in report.findings:
        if f.severity.name in sev:
            sev[f.severity.name] += 1
    old_kernel = hs.get("kind") == "kernel_too_old"
    hsmp_word = "yes" if hs.get("available") else ("no-old-kernel" if old_kernel else "no")
    nxt = None
    if clamped and not hs.get("available") and hs.get("kind") == "kernel_too_old":
        nxt = "sudo provocative bundle"
    elif clamped and not hs.get("available"):
        nxt = "a human loads amd_hsmp (sudo modprobe amd_hsmp), then: sudo provocative cpu"
    elif clamped:
        nxt = "sudo provocative bundle"
    return result_line(report.worst.name, exit=rc, crit=sev["CRIT"], warn=sev["WARN"], info=sev["INFO"],
                       sockets=len(data.get("sockets") or []), clamped=",".join(clamped) or "none",
                       hsmp=hsmp_word, limit_sources=sources, next=nxt)


def cmd_ib(args: argparse.Namespace, runner: Runner) -> int:
    sub = getattr(args, "ib_command", None) or "status"
    if sub == "watch":
        duration = logs.parse_duration(args.duration).total_seconds()
        if args.interval < 0.5:
            print("--interval must be at least 0.5 seconds", file=sys.stderr)
            return EXIT_USAGE
        if args.selector and not ib_sysfs.find(ib_sysfs.discover(args.sysfs_root), args.selector):
            print(f"no IB port matches {args.selector!r}", file=sys.stderr)
            return EXIT_USAGE
        events = ib_watch.watch(sys.stdout, interval=args.interval, duration=duration,
                                selector=args.selector, sysfs_root=args.sysfs_root, as_json=args.json)
        rc = EXIT_WARN if events else EXIT_OK
        if not args.json:
            print(result_line("WATCH", exit=rc, changes=len(events)))
        return rc
    selector = args.selector if sub == "port" else None
    rep = doctor.run(runner, _opts(args, gpu=False, cpu=False, ib_selector=selector,
                                   peer=not getattr(args, "no_peer", False),
                                   mlxlink=not getattr(args, "no_mlxlink", False)))
    ib = rep.check("ib")
    if ib is not None and ib.status == Status.ERROR and selector:
        print(ib.note, file=sys.stderr)
        return EXIT_USAGE
    return _emit(_only(rep, "ib"), args)


def cmd_bundle(args: argparse.Namespace, runner: Runner) -> int:
    from . import capture

    if args.review:
        try:
            text, cap = bundle.review(args.review)
        except (OSError, ValueError, tarfile.TarError) as exc:
            print(f"cannot read {args.review}: {exc}", file=sys.stderr)
            return EXIT_USAGE
        if args.json:
            render.dump_json(cap)
        else:
            sys.stdout.write(text)
            c = cap.get("counts") or {}
            print(result_line("REVIEW", exit=EXIT_OK, path=args.review, captured=c.get("captured"),
                              partial=c.get("partial"), missing=c.get("missing"), skipped=c.get("skipped")))
        return EXIT_OK
    if args.plan:
        ctx = bundle.context(runner, None, args.sysfs_root, window=_window(args), fabric=args.fabric,
                             dcgm_level=args.dcgm_level)
        gpu_count = health_gpu_count(runner)
        ctx["gpu_present"] = ctx["gpu_present"] or bool(gpu_count)
        items = capture.build_plan(ctx)
        if args.json:
            render.dump_json({"context": ctx, "items": [
                {"file": i.file, "title": i.title, "category": i.category, "applies": i.applies,
                 "command": i.command_text(), "needs_root": i.root} for i in items],
                "always": [{"file": f, "title": d} for f, d in capture.DERIVED_DESCRIPTIONS]})
        else:
            sys.stdout.write(capture.render_plan(items, ctx, runner))
            print(result_line("PLAN", exit=EXIT_OK, items=len(items), gpu=ctx["gpu_present"],
                              ib_ports=ctx["ib_ports"], next="sudo provocative bundle"))
        return EXIT_OK
    if args.dcgm_level and args.dcgm_level >= 2:
        print(f"note: dcgmi diag -r {args.dcgm_level} puts load on every GPU and takes a while; "
              "run it only on a drained host.", file=sys.stderr)
    if not args.json:
        print("Collecting a support bundle (`provocative bundle --plan` lists every item)...",
              file=sys.stderr)
    rep = doctor.run(runner, _opts(args, peer=not args.no_peer))
    path, digest, ledger = bundle.build(
        runner, rep, out_path=args.output, full_kernel_log=args.full_kernel_log,
        dcgm_level=args.dcgm_level, bug_report=args.bug_report,
        keep_process_names=args.keep_process_names, fabric=args.fabric, sysfs_root=args.sysfs_root)
    if args.json:
        render.dump_json({"bundle": path, "sha256": digest, "capture": ledger.counts(),
                          "entries": [e.to_dict() for e in ledger.entries], "report": rep.to_dict()})
    else:
        render.report_text(rep, sys.stdout, color=render.use_color(sys.stdout, args.no_color),
                           show_tables=False)
        print()
        sys.stdout.write(capture.render_report(ledger.entries, path, digest, os.path.getsize(path)))
        print("\nBefore you send it: the list above is everything in the file. To look again later:")
        print(f"  provocative bundle --review {path}")
        print("Then send the file to Provocative support, with the summary from `provocative report`.")
        c = ledger.counts()
        print(result_line("BUNDLE", exit=exit_code_for(rep.checks), health=rep.worst.name, path=path,
                          sha256=digest, captured=c["captured"], partial=c["partial"], missing=c["missing"],
                          skipped=c["skipped"], next=f"provocative report --bundle {path}"))
    return exit_code_for(rep.checks)


def health_gpu_count(runner: Runner) -> int:
    from .gpu import health as gpu_health

    return gpu_health.count_pci_gpus(runner) or 0


def cmd_report(args: argparse.Namespace, runner: Runner) -> int:
    rep = doctor.run(runner, _opts(args))
    digest = None
    if args.bundle and os.path.exists(args.bundle):
        import hashlib

        with open(args.bundle, "rb") as fh:
            digest = hashlib.sha256(fh.read()).hexdigest()
    if args.json:
        render.dump_json({"text": ticket.render(rep, args.bundle, digest), "report": rep.to_dict()})
    else:
        sys.stdout.write(ticket.render(rep, args.bundle, digest))
        print(result_line("REPORT", exit=exit_code_for(rep.checks), health=rep.worst.name))
    return exit_code_for(rep.checks)


def main(argv: Optional[List[str]] = None, runner: Optional[Runner] = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        _window(args)
    except ValueError as exc:
        parser.error(str(exc))
    if args.command == "version":
        print(f"provocative-cli {__version__}")
        return EXIT_OK
    if args.command == "guide":
        return cmd_guide(args, Runner())
    if args.host_root not in ("", "/") and not os.path.isdir(os.path.join(args.host_root, "etc")):
        if args.host_root == os.environ.get("PROVOCATIVE_HOST_ROOT"):
            print(f"note: the host's filesystem is not mounted at {args.host_root}; "
                  "results describe the container only. Run with -v /:/host:ro (see README).",
                  file=sys.stderr)
            args.host_root = "/"
        else:
            parser.error(f"--host-root {args.host_root}: not a root filesystem (no etc/ inside)")
    runner = runner or Runner(host_root=args.host_root, prefer_host=args.prefer_host_tools)
    handlers = {
        "doctor": cmd_doctor,
        "gpu": cmd_gpu,
        "ib": cmd_ib,
        "cpu": cmd_cpu,
        "bundle": cmd_bundle,
        "report": cmd_report,
        "guide": cmd_guide,
    }
    if args.command == "version":
        print(f"provocative-cli {__version__}")
        return EXIT_OK
    if args.command is None:
        args.command = "doctor"
        for k, v in (("skip_gpu", False), ("skip_ib", False), ("no_peer", False), ("no_mlxlink", False),
                     ("skip_cpu", False), ("no_cpu_probe", False)):
            setattr(args, k, v)
    try:
        return handlers[args.command](args, runner)
    except KeyboardInterrupt:
        return 130
    except BrokenPipeError:
        return EXIT_OK
    except Exception as exc:  # pragma: no cover - last-resort guard
        print(f"provocative-cli internal error: {type(exc).__name__}: {exc}\n"
              "Please report this with the command you ran.", file=sys.stderr)
        if os.environ.get("PROVOCATIVE_DEBUG"):
            raise
        return EXIT_INTERNAL


__all__ = ["main", "CheckResult"]
