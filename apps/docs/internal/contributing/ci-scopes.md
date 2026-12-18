---
title: CI scopes
sidebar_position: 3
---

Pull-request CI (`.github/workflows/ci.yml`) tests only the scopes a PR
affects. [`tools/ci/scopes.py`](https://github.com/Gepsonka/JustERP/blob/master/tools/ci/scopes.py) maps changed
files to scopes in [`tools/ci/scopes.toml`](https://github.com/Gepsonka/JustERP/blob/master/tools/ci/scopes.toml);
everything that depends on a changed scope is retested too (for example a
change to `erp-core` also runs `api`, `worker`, `mcp`, `erp-cli` and the
database tests). Business modules under `modules/` are picked up
automatically with the dependencies from their `module.yaml`. Releases run
every scope. The **CI result** job is the one to require in branch
protection.

Preview what a change would run **(verified)**:

```bash
python3 tools/ci/scopes.py --base origin/master
python3 tools/ci/scopes.py --files apps/docs/internal/contributing/index.md
```

## Runners and pinned tools

CI runs on [Ubicloud](https://www.ubicloud.com/docs/github-actions-integration)
runners (Ubuntu 24.04, compatible with GitHub's `ubuntu-24.04` image). Every
job in `.github/workflows/` runs on `${{ vars.CI_RUNNER || 'ubicloud-standard-2' }}`,
except the heavy jobs (`e2e`, `pilot`, `selfhost` in `tests.yml` and `kind` in
`helm.yml`), which run on `${{ vars.CI_RUNNER || 'ubicloud-standard-4' }}`.
The Ubicloud Managed Runners GitHub App must be installed on the repository
for these labels to pick up jobs.

To move CI to another runner pool, set the repository variable `CI_RUNNER`
under Settings, Secrets and variables, Actions, Variables (for example
`ubuntu-24.04` to go back to GitHub-hosted runners); no workflow change is
needed, and while it is set every job uses that one runner. Deleting the
variable moves CI back to Ubicloud. Ubicloud's transparent cache serves
`actions/cache` and the setup actions' caches without a workflow change.

Containers in CI run on rootless podman, not Docker. Jobs that start
containers (`db`, `upgrade`, `pilot`, `selfhost` and the Helm `kind` job)
first run the local `.github/actions/setup-podman` action. It starts
podman's API socket, makes `podman compose` use the runner image's Compose
v2 (so `up --wait` behaves as it does on Docker), and stops Docker so a step
that still calls it fails loudly. The kind job uses kind's podman provider
(`KIND_EXPERIMENTAL_PROVIDER=podman`). `tools/ci/selfhost-smoke.sh` keeps
`docker compose` by default; CI runs it with `COMPOSE="podman compose"`.

Tool versions are pinned so a release cannot change CI behaviour:

- uv: `astral-sh/setup-uv` takes `version: 0.13.11`, the version developers
  use locally.
- Node: `actions/setup-node` takes an exact `node-version` (`22.23.2`).
- pnpm: `pnpm/action-setup` reads the `packageManager` field of the root
  `package.json`, the single place to change it.

`tools/ci/tests/test_ci_workflows.py` fails when a job loses the variable or a
setup step loses its pin. Bump the uv and Node pins in every workflow in the
same change.

## Docs scope

Changes to the site (`apps/docs/**`), the rendered root files
(`ARCHITECTURE.md`, `README.md`, `skills/**`), or the lockfile run the
`docs` job: a full `pnpm install --frozen-lockfile` followed by
`pnpm --filter @justerp/docs build`, with broken links, anchors and Markdown
links set to fail the build. Run it locally before pushing docs:

```bash
pnpm --filter @justerp/docs build
pnpm --filter @justerp/docs start    # preview at http://localhost:3149
```

## How the root files are rendered

`README.md`, `ARCHITECTURE.md` and `skills/*.md` stay at the repository
root because code, tickets and tooling refer to them by name — there is no
second committed copy. Before every `build` and `start`, the prebuild
script `apps/docs/scripts/copy-root-docs.mjs` stages them into the
git-ignored `apps/docs/root-docs/` directory, and a third docs-plugin
instance renders that directory under `/root/`. Docs pages link to them by
rendered route (for example `../../root-docs/ARCHITECTURE.md#27-decisions`
from a page in `internal/contributing/`), so the broken-link gate covers
those links.

The script copies `README.md` and `ARCHITECTURE.md` byte for byte. For
`skills/*.md` it additionally strips the leading agent-harness front matter
(`name:`, `description:`, ...), which is not valid YAML and which the docs
plugin's front-matter parser would choke on — the root files themselves are
never modified. A straight plugin `path` at the repo root was rejected for
this reason; a hand-maintained copy was rejected because this one always
regenerates from the files on disk.
