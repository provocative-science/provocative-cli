# CI/CD (workflows not active yet)

`github-workflows/` holds the three workflows. They are parked here because the token that
created the repository has no `workflow` scope (GitHub refuses any push touching
`.github/workflows`). Activation is a one-time job for an org owner.

| Workflow | Trigger | What it does |
|---|---|---|
| `ci.yml` | push to main, tags `v*`, PRs | ruff + unit tests on Python 3.8/3.10/3.12/3.13 (in `python:X-slim` containers); builds the image; runs the image tests (`tests/container`: the runner itself plus a simulated GPU + InfiniBand host); uploads `provocative.pyz`; on push pushes `ghcr.io/provocative-science/provocative-cli-internal:{sha-…,main,vX.Y.Z}` |
| `release.yml` | tags `v*` | draft GitHub release with wheel, sdist, `provocative.pyz`, `SHA256SUMS` |
| `promote.yml` | manual | copies a validated internal image by digest to `ghcr.io/provocative-science/provocative-cli:{vX.Y.Z,latest}` and signs it (cosign keyless); needs `docs/validation/vX.Y.Z.md` with `Verdict: PASS` at the tag and the `customer-release` environment's approval |

## Activate (one time)

1. Workflows: from a checkout whose token has the `workflow` scope
   (`gh auth refresh -h github.com -s workflow`):

       git mv ci/github-workflows .github/workflows && git commit -m "ci: activate workflows" && git push

2. Self-hosted runners (optional; otherwise jobs use GitHub-hosted runners, which also work):
   add this repository to the organisation's self-hosted runner group and to the runner pool's
   lease writer (internal runbook). The jobs then use the self-hosted pool while its lease
   variable `CI_POOL_UP_UNTIL_LIGHT` is set, and GitHub-hosted runners otherwise.
3. Environment: repo Settings -> Environments -> new `customer-release`, required reviewer = the
   release owner.
4. First customer promotion: after `promote.yml` creates `ghcr.io/provocative-science/provocative-cli`,
   an org owner sets that package's visibility to **Public** (package settings; there is no API
   for it). The `-internal` package stays private.

## Validate a release on real GPU hosts

`tools/validate_on_host.sh` runs the single-file build and the image on one host (outside as
user and root, inside plain and with GPU injection), copies the bundles back and cleans up.
Record the results in `docs/validation/vX.Y.Z.md` (template: the newest file there).
