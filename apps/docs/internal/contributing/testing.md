---
title: Testing, lint and types
sidebar_position: 2
---

Run the suites below in order. Database-backed suites need the local stack
from [Setup](index.md#setup-clone-to-green) (`DATABASE_URL` pointing at it);
pure suites run anywhere.

```bash
uv run erp db test                                 # pgTAP: constraints, tenant keys, triggers
```

```bash
# Python, excluding tests marked `db` (this is what CI runs per scope):
uv run --all-packages --all-groups pytest packages/erp-core/tests packages/erp-remote-sdk/tests apps/api/tests apps/mcp/tests -m "not db" -q
```

```bash
# Python database tests (what CI's `database tests` jobs run; needs DATABASE_URL):
uv run pytest -m db packages/erp-core/tests apps/api/tests apps/worker/tests apps/mcp/tests tools/erp-cli/tests modules/*/tests -q \
  --ignore=packages/erp-core/tests/test_module_upgrade.py
```

```bash
pnpm test:unit                                      # Vitest across workspaces
pnpm e2e                                            # Playwright (Chromium, hermetic)
PILOT_PASSWORD='…' pnpm test:e2e:live                # live pilot flows (real API/DB/UI)
```

`pnpm e2e` runs the specs in `apps/web/e2e` against the dev server and then
those in `apps/web/e2e-built` against the built app (`vite build` with the
shared modules, as the web image serves it). To run one part, or one spec:

```bash
pnpm --filter @justerp/web exec playwright test crud                        # dev server
pnpm --filter @justerp/web exec playwright test -c playwright.built.config.ts  # built app
```

The live pilot flows need a database, the auth sidecar and a pilot password; see
[Pilot tenant](pilot.md) for the stack bring-up, the required
environment, and what each failure maps to.

A test that needs a database carries the `db` marker
(`pytestmark = pytest.mark.db`). CI runs those in parallel jobs; a new test
file joins the job that lists its directory, and a new module's tests join the
`modules` job, without any change to CI. A `db` test in a directory that no job
lists fails the check `tools/ci/check_db_test_shards.py`: see
[Database tests in CI](ci-scopes.md#database-tests).

Those jobs run in separate processes, and a module change runs only some
directories, so a test must not rely on another one having run before it:

- create what it needs, such as the S3 bucket (the printing and reporting
  `conftest.py` do) or the services modules provide
  (`build_engine_registries`);
- put back what it changes for the whole process or database: the feature and
  service registries, and rows that belong to installed modules (use scratch
  module names).

The unit tests of the form talk to a stub of the API. What it answers after a
save got lost or a right went is recorded in
`apps/web/src/test/serverAnswers.json`, and
`apps/api/tests/test_form_answers.py` compares that with the real API. If you
change such an answer on purpose, record it anew with
`UPDATE_SERVER_ANSWERS=1 uv run pytest apps/api/tests/test_form_answers.py`,
and format the file with Prettier.

A full green run is: `erp db test`, both pytest invocations, `pnpm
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

The license check enforces [`license-policy.toml`](https://github.com/Gepsonka/JustERP/blob/master/license-policy.toml):
only the listed permissive and GPL-family licenses are allowed, never AGPL,
SSPL, BUSL, Elastic, Commons Clause, non-commercial, or unlicensed code. A new
GPL dependency makes the combined work GPL, so call it out in the PR (see
[`ARCHITECTURE.md` §27](/root/ARCHITECTURE#27-decisions)).

```bash
pnpm audit --prod --audit-level high
```

The audit gate only sees production dependencies. The docs site keeps its
whole toolchain (Docusaurus, React, Mermaid) in `devDependencies`: it ships a
static build, nothing from `apps/docs` runs as an npm service in production.
The known high/critical findings inside the Docusaurus build tree (tinypool,
serialize-javascript) are build-time only and unreachable from the served
static pages, so they stay out of the `--prod` audit until upstream releases
fixed versions.
