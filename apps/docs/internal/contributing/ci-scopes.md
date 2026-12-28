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
automatically with the dependencies from their `module.yaml`. A module whose
checks also cover files of other modules names them in `[module_paths]`: the
labels module draws the labels every module ships, and the printing module checks
who may print the documents of every module. Releases run every scope. The **CI result** job is the one to require in branch
protection.

Preview what a change would run **(verified)**:

```bash
python3 tools/ci/scopes.py --base origin/master
python3 tools/ci/scopes.py --files apps/docs/internal/contributing/index.md
```

## Database tests

The `db` scope runs two kinds of jobs in `tests.yml`:

- **database (migrations + pgTAP)**: applies the platform migrations, runs the
  schema drift check, installs every module and runs `erp db test`.
- **database tests (`<shard>`)**: `pytest -m db`, split into parallel jobs so
  that a pull request does not wait for one long run. Each job starts its own
  Postgres and RustFS, installs every module and runs its test directories. The
  metadata [upgrade suite](upgrade-tests.md) keeps its own `upgrade` job.

The split is `[db_tests]` in `tools/ci/scopes.toml`. `modules/*/tests` there
stands for every module that no shard names, so a new module needs no entry.
`scopes.py` picks the directories for a pull request:

| What changed                                                                                                                          | Database tests that run                                                            |
| ------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------- |
| Nothing in the `db` scope (docs, frontend package)                                                                                    | none                                                                               |
| `apps/mcp/**` only                                                                                                                    | `apps/mcp/tests`                                                                   |
| Files of one or more modules                                                                                                          | every directory outside `modules/`, plus the modules the change can affect (below) |
| Anything else in the `db` scope: engine, API, CLI, `db/**`, locks, the schemas the engine loads, `docker-compose.yml`, `.env.example` | everything                                                                         |

A push to `master` and a release run everything, whatever changed.

A module change can affect:

1. the module itself and every module that depends on it (`depends` in
   `module.yaml`);
2. every module that `uses` one of their features, or whose tests name one of
   them (an import of `erp_<name>`, an entity or table such as
   `crm.Customer`, or the quoted module name). A module only acts for a tenant
   that enabled it, and tests enable modules by name. A module's `*_attacks.py`
   does not count: the isolation walk in `apps/api/tests` runs it, and every
   module change selects that;
3. the `walkers` in `[db_tests]`: module suites that work on whatever is
   installed (export, anonymization, configuration kinds, query reports);
4. for a module with a ledger entity (accounting, inventory), every module that
   works with a ledger: cancelling a document makes the kernel read all
   installed ledgers.

The platform suites (`apps/api`, `packages/erp-core`, `apps/worker`,
`apps/mcp`, `tools/erp-cli`) always run with a module change: they run against
a database with every module installed, and include the checks that walk over
all of them, such as tenant isolation of every entity, the schema tests and the
module dependency guards. When a module suite starts to loop over every
installed module, add it to `walkers`.

The `depends`, `uses`, `provides` and `ledger` entries are read twice: from the
pull request and from its base commit. A change that removes one still runs the
suites it connected.

A module's code, `module.yaml` or `pyproject.toml` also runs the OpenAPI contract
check (`openapi` job), because modules mount routes into the committed snapshot.
The tenant SQL guard job runs the commit guards and the one-definition-per-table
check for every module change.

`tools/ci/check_db_test_shards.py` (a step of the tenant SQL guard job) collects
every `db` test of the repository and fails when one is in no job or in two. A
test file or `conftest.py` anywhere selects the `ci-tools` scope, so the check
runs for every pull request that can add a test. Run it locally; it needs no
database:

```bash
uv run python tools/ci/check_db_test_shards.py
```

To keep the jobs of similar length, compare their durations in the job logs
(each prints its slowest tests) and move directories between shards. A shard may
also name a single test file of a directory another shard runs; that job then
leaves the file out (the tenant isolation suites of `apps/api/tests` run in the
`isolation` job this way). A new shard is one entry in `[db_tests.shards]`.

## Self-hosting tests

Two jobs start a whole stack and sign in to it:

- **`selfhost`**: the quick start, with the repository's `docker-compose.yml` and its
  development images.
- **`distribution`**: what somebody gets who hosts JustERP. `erp build` writes the
  Compose file, the job builds the images from it, web image included, and
  `tools/ci/distribution_smoke.py` then saves a customer, attaches a file, prints a
  list and receives a webhook. It runs for changes to the generator
  (`tools/erp-cli/src/erp_cli/build*.py`), the lock files, the list of modules and the
  few files that only go into these images. A change elsewhere can break it as well;
  then `master` shows it, where every job runs.

Locally, with ports of your own if the usual ones are taken (`--keep` leaves the
stack running):

```bash
WEB_PORT=8180 API_PORT=8100 RUSTFS_PORT=9100 uv run python tools/ci/distribution_smoke.py
```

## Runners and pinned tools

CI runs on [Ubicloud](https://www.ubicloud.com/docs/github-actions-integration)
runners (Ubuntu 24.04, compatible with GitHub's `ubuntu-24.04` image). Every
job in `.github/workflows/` runs on `${{ vars.CI_RUNNER || 'ubicloud-standard-2' }}`,
except the heavy jobs (`e2e`, `pilot`, `selfhost`, `distribution` in `tests.yml` and `kind` in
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
containers (`db`, `db-tests`, `upgrade`, `pilot`, `selfhost`, `distribution` and the Helm
`kind` job) first run the local `.github/actions/setup-podman` action. It starts
podman's API socket, makes `podman compose` use the runner image's Compose
v2 (so `up --wait` behaves as it does on Docker), and stops Docker so a step
that still calls it fails loudly. The kind job uses kind's podman provider
(`KIND_EXPERIMENTAL_PROVIDER=podman`). `tools/ci/selfhost-smoke.sh` keeps
`docker compose` by default, and so does `tools/ci/distribution_smoke.py`; CI runs both
with `COMPOSE="podman compose"`.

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
