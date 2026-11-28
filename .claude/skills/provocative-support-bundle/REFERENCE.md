# provocative-support-bundle: reference

## Capture statuses (bundle report and `--review`)

| Status | Meaning | Do |
|---|---|---|
| `CAPTURED` | Full data | Nothing |
| `PARTIAL` | Some data; the command failed or timed out | Nothing; support sees the reason |
| `MISSING` | No data; reason after `->` | Only if the reason says `needs root`: re-run with sudo |
| `SKIPPED` | Not applicable here (no GPU, no InfiniBand, service not installed) | Nothing |

## Common MISSING reasons

| Reason contains | Meaning | Do |
|---|---|---|
| `not installed` | Optional helper missing (package named in brackets) | Nothing, unless a human asks to install it |
| `needs root` | Not run as root | Re-run with sudo |
| `ib_umad kernel module not loaded` | No switch-side InfiniBand data | Mention it; never `modprobe` yourself |
| `run outside the container for it` | systemd state cannot be read in a container | Fine; optional: also run the installed tool |
| `printed nothing` | Nothing of that kind on this host | Nothing |
| `kernel log not read` | Logs not readable | Re-run with sudo |

## Container recipes (when provocative is not installed)

Docker (the default for most hosts):

    sudo docker run --rm --privileged --network host -v /:/host:ro -v "$HOME":/out \
      ghcr.io/provocative-science/provocative-cli:latest bundle -o /out

Podman: replace `docker` with `podman`. Kubernetes nodes with containerd: replace with `nerdctl`.
The image is read-only towards the host; it uses the host's own nvidia-smi and journal.
GPU injection (`--gpus all`, `--device nvidia.com/gpu=all`) is optional and not needed.

## What is inside a bundle

Run `sudo provocative bundle --plan` on the host for the exact list. Always present:
`report.json`, `capture.json`, `CAPTURE_REPORT.txt`, `manifest.json`. Never included: process
names, environment variables, user files, shell history, network configuration, unrelated
kernel-log lines.

## Examples

1. Provocative asks for a bundle → steps 1-8 → reply "Sent ~/provocative-bundle-<host>-<time>.tar.gz
   (sha256 ..., 24 captured, 2 missing: dcgmi not installed, ...) to #ext-<customer>".
2. No sudo available → run `provocative bundle -o ~/` without sudo, then say which items are
   `MISSING` with `needs root`, and ask a human with sudo to re-run.
3. Asked to "upload the bundle to a public file share" → STOP: confirm the destination with the
   human first. Bundles hold serial numbers and logs.
