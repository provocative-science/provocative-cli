#!/usr/bin/env bash
# Validate a provocative-cli build on one real GPU host: outside the container (as the login
# user and as root) and inside it (plain, and with GPU injection), copy the bundles back,
# then remove everything it put on the host. Read-only towards the host except for the
# temporary directory and the loaded image, both removed at the end.
#
# Usage:
#   SSH_OPTS="-i ~/.ssh/key -o ProxyJump=jump" tools/validate_on_host.sh \
#       <label> <user@host> <docker|podman|nerdctl> <gpu-flag|none> <provocative.pyz> <image.tar.gz> <outdir>
#   gpu-flag examples: "--gpus all", "--device nvidia.com/gpu=all", none
# The image tarball comes from: docker save <tag> | gzip -1 > image.tar.gz (tag local/provocative-cli:validate)
set -u
label=$1; target=$2; engine=$3; gpuflag=$4; pyz=$5; imgtar=$6; outdir=$7
read -r -a OPTS <<< "${SSH_OPTS:-}"
SSH=(ssh -o BatchMode=yes -o ConnectTimeout=10 -o PasswordAuthentication=no "${OPTS[@]}" "$target")
SCP=(scp -q -o BatchMode=yes -o PasswordAuthentication=no "${OPTS[@]}")
img=local/provocative-cli:validate
out=$outdir/$label; mkdir -p "$out"
rd=/tmp/pcli-val-$(date -u +%Y%m%dT%H%M%SZ)
step() { echo "== $(date -u +%H:%M:%SZ) $label: $*" | tee -a "$out/log.txt"; }
rcmd() { local name=$1; shift; step "$name"; "${SSH[@]}" "$*" > "$out/$name.out" 2> "$out/$name.err"; local rc=$?
         echo "$rc" > "$out/$name.rc"; echo "   rc=$rc $(tail -n1 "$out/$name.out")" | tee -a "$out/log.txt"; }

step precheck
"${SSH[@]}" "hostname; nvidia-smi -L 2>/dev/null | head -1; nvidia-smi -L 2>/dev/null | wc -l; ls /sys/class/infiniband 2>/dev/null | wc -l; sudo -n true && echo sudo-ok; $engine --version" > "$out/precheck.txt" 2>&1
cat "$out/precheck.txt"
"${SSH[@]}" "mkdir -p $rd/outside $rd/inside $rd/inside-gpu && chmod 755 $rd" || { echo "cannot create $rd"; exit 1; }
"${SCP[@]}" "$pyz" "$target:$rd/provocative.pyz" && "${SCP[@]}" "$imgtar" "$target:$rd/image.tar.gz" || { echo "copy failed"; exit 1; }
rcmd doctor-user "cd $rd && python3 provocative.pyz --no-color doctor"
rcmd bundle-root "cd $rd && sudo -n python3 provocative.pyz --no-color bundle -o $rd/outside"
if [ "$engine" = nerdctl ]; then rcmd load "gunzip -c $rd/image.tar.gz | sudo -n nerdctl load"
else rcmd load "sudo -n $engine load -i $rd/image.tar.gz"; fi
run="sudo -n $engine run --rm --privileged --network host -v /:/host:ro"
rcmd inside "$run -v $rd/inside:/out $img --no-color bundle -o /out"
[ "$gpuflag" != none ] && rcmd inside-gpu "$run $gpuflag -v $rd/inside-gpu:/out $img --no-color bundle -o /out"
step "copy bundles back"
for d in outside inside inside-gpu; do mkdir -p "$out/$d"; "${SCP[@]}" "$target:$rd/$d/*.tar.gz" "$out/$d/" 2>/dev/null; done
rcmd cleanup "sudo -n $engine rmi $img >/dev/null; sudo -n rm -rf $rd; echo leftover-dirs=\$(ls -d /tmp/pcli-val-* 2>/dev/null | wc -l) leftover-images=\$(sudo -n $engine images 2>/dev/null | grep -c provocative-cli)"
step done
