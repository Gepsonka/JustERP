# Contributing to JustERP

This guide takes you from a fresh clone to a green test run. It covers only
building **JustERP itself** (the platform in this repository). If you want to
build a _module_ in its own repository, read
[`ARCHITECTURE.md` §9.10](../../ARCHITECTURE.md#910-module-development-environment-erp-dev-erp-test)
(`erp dev` / `erp test` from a module checkout) after working through this guide.

Start with the [architecture index](architecture.md) and the
[runbooks](runbooks/migrations.md); the full design is in
[`ARCHITECTURE.md`](../../ARCHITECTURE.md) (`§21` is this guide's upstream source).

> Command provenance: every command below was checked against this repo
> (`README.md`, `pyproject.toml`, root `package.json`, `tools/erp-cli`,
> `.github/workflows`). Commands marked **(not run here)** are documented from
> those sources but were not executed in a live environment while writing this
> guide — `supabase` commands because they need Docker and touch the shared
> local database, database-backed commands because they need a running stack.

## Prerequisites

| Tool           | Version                                 | Check                |
| -------------- | --------------------------------------- | -------------------- |
| Docker         | running daemon                          | `docker info`        |
| Supabase CLI   | current                                 | `supabase --version` |
| uv + Python    | Python 3.12+ (`uv python install 3.12`) | `uv --version`       |
| Node.js + pnpm | pnpm 10 (`packageManager: pnpm@10.0.0`) | `pnpm --version`     |

Install the orchestration-harness skills referenced under
[Conventions](#conventions) if your agent setup does not provide them; the
filenames below are relative to the repo root.

## Setup: clone to green

```bash
git clone <justerp-url> && cd justerp
cp .env.example .env
```

Start Postgres, Auth, Storage and Realtime **(not run here)**:

```bash
supabase start
supabase migration up
```

Install dependencies:

```bash
uv sync --all-packages --all-groups
pnpm install
```

Install every module (migrations + metadata sync, in dependency order)
**(not run here — needs the local database)**:

```bash
uv run erp modules install --all
```

Create a demo tenant with a login and sample data **(not run here)**. Note that
`--admin-email` is required — the one-liner in the root `README.md` omits it
(see [Open questions](#open-questions)):

```bash
uv run erp tenant create demo --admin-email admin@example.com --with-sample-data
```

Run everything with reload and prefixed logs (API + worker + web app;
Ctrl+C stops all of them) **(not run here)**:

```bash
uv run erp dev
```

Other daily commands (all verified via `erp --help`; `*_list-style_*` reads are
safe without a database, the rest need one):

```bash
uv run erp modules list                  # versions, installed state, enabled tenants
uv run erp modules upgrade --all         # new migrations + re-sync metadata
uv run erp tenant enable demo crm        # enable a module (dependencies first)
uv run erp tenant list                   # all tenants
uv run erp tenant show demo              # one tenant: modules, users, roles
uv run erp metadata compile --check      # compile every entity for every tenant
```

## Testing

Run the suites below in order. Database-backed suites need the local stack from
[Setup](#setup-clone-to-green) (`DATABASE_URL` pointing at it); pure suites run
anywhere.

```bash
supabase test db                                   # pgTAP: constraints, RLS, triggers
```

```bash
# Python, excluding tests marked `db` (this is what CI runs per scope):
uv run --all-packages --all-groups pytest packages/erp-core/tests packages/erp-remote-sdk/tests apps/api/tests apps/mcp/tests -m "not db" -q
```

```bash
# Python database tests (what the CI `db` job runs; needs DATABASE_URL and ENGINE_DATABASE_URL):
uv run pytest -m db packages/erp-core/tests apps/api/tests apps/worker/tests tools/erp-cli/tests -q
```

```bash
pnpm test:unit                                      # Vitest across workspaces
pnpm e2e                                            # Playwright (Chromium)
```

A full green run is: `supabase test db`, both pytest invocations, `pnpm
test:unit`, `pnpm e2e`. **(Not run here end to end**: this guide's environment
had no live database; `pnpm typecheck` was run and passes. Say which suites
you ran in your PR description.)

## Lint, types, licenses

```bash
uv run --all-packages --all-groups ruff format --check packages apps tools
uv run --all-packages --all-groups ruff check .
uv run --all-packages --all-groups mypy packages apps tools
```

```bash
pnpm lint && pnpm typecheck
pnpm --filter @justerp/ui build:theme --check
```

```bash
uv run --all-packages --all-groups python tools/license-check/check_licenses.py
```

The license check enforces [`license-policy.toml`](../../license-policy.toml):
only the listed permissive and GPL-family licenses are allowed, never AGPL,
SSPL, BUSL, Elastic, Commons Clause, non-commercial, or unlicensed code. A new
GPL dependency makes the combined work GPL, so call it out in the PR (see
[`ARCHITECTURE.md` §27](../../ARCHITECTURE.md#27-open-decisions)).

## CI scopes

Pull-request CI (`.github/workflows/ci.yml`) tests only the scopes a PR
affects. [`tools/ci/scopes.py`](../../tools/ci/scopes.py) maps changed files to
scopes in [`tools/ci/scopes.toml`](../../tools/ci/scopes.toml); everything that
depends on a changed scope is retested too (for example a change to `erp-core`
also runs `api`, `worker`, `mcp`, `erp-cli` and the database tests). Business
modules under `modules/` are picked up automatically with the dependencies from
their `module.yaml`. Releases run every scope. The **CI result** job is the one
to require in branch protection.

Preview what a change would run **(verified)**:

```bash
python3 tools/ci/scopes.py --base origin/master
python3 tools/ci/scopes.py --files docs/internal/README.md
```

Documentation-only changes (`README.md`, `ARCHITECTURE.md`, `docs/**`,
`skills/**`) run only the `docs` scope: the stdlib-only link checker
[`tools/ci/check_doc_links.py`](../../tools/ci/check_doc_links.py), which
validates relative links and `#anchor` targets without network access. Run it
locally before pushing docs:

```bash
python3 tools/ci/check_doc_links.py
```

## Conventions

Shared rules live in [`skills/`](../../skills/CLEAN_CODE.md):

- [`CLEAN_CODE.md`](../../skills/CLEAN_CODE.md): language-agnostic rules and ERP invariants
- [`FASTAPI.md`](../../skills/FASTAPI.md): Python via uv, pytest
- [`SUPABASE.md`](../../skills/SUPABASE.md): schema, RLS, ledgers, pgTAP
- [`REACT.md`](../../skills/REACT.md): TypeScript and pnpm, Vitest
- [`FRONTEND_TESTING.md`](../../skills/FRONTEND_TESTING.md): Vitest unit tests and Playwright E2E
- [`MCP.md`](../../skills/MCP.md): the MCP server for AI agents

Plus the rules that apply to every change:

- **Database:** migrations are **forward-only** — never edit an applied file;
  add a new numbered file instead and follow expand/contract (new shape first,
  old shape removed one release later). Keep RLS forced and tenant-scoped, and
  keep the `anon`/`authenticated` roles without grants on business tables. Never
  run `supabase db reset`, `supabase stop`, or anything that resets the shared
  local database. Details: [migrations runbook](runbooks/migrations.md).
- **Checksums:** module migrations are recorded with SHA-256 in
  `meta.module_migrations`; a changed file fails the install with
  `MigrationChecksumError` instead of silently diverging.
- **UI:** use theme tokens, never hard-coded colors or radii. Icons are
  `lucide-react` only (named imports, Tailwind-sized, `aria-hidden` when
  decorative); never inline SVG, other icon packages, or emoji/Unicode glyphs
  as icons.
- Every new behavior gets tests. Never weaken, skip, or delete a test to make
  it pass.

## Adding a module

A module is a folder in `modules/` with a `module.yaml` manifest, entity/view
YAML in `metadata/`, SQL `migrations/`, optional Python (controllers, hooks,
routes, jobs), and an optional frontend package. Follow
[`ARCHITECTURE.md` §9](../../ARCHITECTURE.md#9-module-system) for the layout and
§25 for the end-to-end worked example (a `quality` module extending
`inventory` without touching it); use the [modules runbook](runbooks/modules.md)
for install/upgrade operations and the [migrations runbook](runbooks/migrations.md)
for the migration rules. There is no `erp module new` scaffolding in this
repo's CLI yet (planned under §9.10); copy `modules/core/` as the starting
point and validate with:

```bash
uv run erp modules install <name>
uv run erp tenant enable demo <name>
uv run erp metadata compile --check
```

## Open questions

- The root `README.md` quick-start says
  `uv run erp tenant create demo --with-sample-data`, but `erp tenant create`
  requires `--admin-email`. Either the README one-liner or the CLI default
  needs a decision; this guide documents the working form. (Not changed here:
  `README.md` is outside `docs/internal/`.)
- `ARCHITECTURE.md` §21 shows `supabase migration up`, `erp modules install
--all`, and `pnpm --filter web dev`, while CI uses `supabase migration up
--local`, per-module installs, and `uv run erp dev`. Worth aligning when §21
  is next edited.
