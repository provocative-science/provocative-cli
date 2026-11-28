# CI/CD

The workflows live in `.github/workflows/`:

| Workflow | Trigger | What it does |
|---|---|---|
| `ci.yml` | push to main, tags `v*`, PRs | ruff + unit tests on Python 3.8/3.10/3.12/3.13 (in `python:X-slim` containers); builds the image; runs the image tests (`tests/container`: the runner itself plus a simulated GPU + InfiniBand host); uploads `provocative.pyz`; on push, pushes `ghcr.io/provocative-science/provocative-cli-internal:{sha-…,main,vX.Y.Z}` |
| `release.yml` | tags `v*` | draft GitHub release with wheel, sdist, `provocative.pyz`, `SHA256SUMS` |
| `promote.yml` | manual (`version`, `latest`) | copies a validated internal image by digest to `ghcr.io/provocative-science/provocative-cli:{vX.Y.Z,latest}` and signs it (cosign keyless); needs `docs/validation/vX.Y.Z.md` with `Verdict: PASS` at the tag and the `customer-release` environment's approval |

Jobs run on the organisation's self-hosted runner pool while its lease variable
(`CI_POOL_UP_UNTIL_LIGHT`) is set for this repository, otherwise on GitHub-hosted runners.

## Release a version

1. Bump `src/provocative_cli/__init__.py`, add a CHANGELOG entry and `docs/validation/vX.Y.Z.md`
   (validate on real GPU hosts with `tools/validate_on_host.sh`; template: the newest record).
2. Tag `vX.Y.Z` on main and push the tag: CI pushes the internal image, `release.yml` drafts the
   release.
3. Run `promote.yml` for `vX.Y.Z` and approve it in the `customer-release` environment; then
   publish the draft release.
