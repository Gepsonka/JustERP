# JustERP

A metadata-driven, modular ERP that aims to be as customizable and extensible as Odoo or ERPNext, built on PostgreSQL, FastAPI, a BetterAuth sidecar and React (shadcn/ui).

## Goal

The first aim is **feature parity with Odoo**: everything its free (Community) and paid (Enterprise) modules do, delivered on JustERP's metadata-driven, extensible core. That covers the full range of Odoo's apps, for example sales, CRM, subscriptions, purchasing, inventory, manufacturing, quality and maintenance, accounting and finance, documents and signatures, HR and payroll, projects and timesheets, helpdesk and field service, point of sale, e-commerce and website, marketing, and the country localizations.

Parity is measured by what the software can do, not by its code. JustERP is designed from scratch around its own architecture, and no Odoo source code is copied (Odoo Enterprise is proprietary). The roadmap builds the platform first, then the core business modules, then the breadth.

> **Status:** early development (Phase 0, proof of concept). Built so far: tenancy and the BetterAuth identity sidecar (its own identity database, token claims from the engine, JWT verification via JWKS, tenant-scoped transactions), the engine's extension registries (controllers, lifecycle hooks, services), the filter DSL and the safe expression language, metadata tables with YAML sync and the patch engine, the theme tokens, and the frontend module registries. There is no usable UI yet; the first screens (sign-in, Customer list and form) are next. The full design is in [`ARCHITECTURE.md`](ARCHITECTURE.md) and the plan is on the [roadmap](https://github.com/Gepsonka/JustERP/issues/82).

## Why JustERP

- **Metadata first.** Entities, fields, views, workflows, permissions and reports are data. The UI, API, validation and reports are generated from it.
- **Apps, Odoo-style.** Everything is a module. Admins enable apps per tenant from an Apps catalog, and bridge modules (`auto_install`) connect apps without coupling them.
- **Extend, never fork.** Modules change other modules only through declared extension points: entity and view patches, lifecycle hooks, controller mixins, services, frontend slots and widgets.
- **No-code customization that survives upgrades.** Tenant custom fields, form layouts, workflows, permissions and print formats are stored as separate layers on top of module definitions.
- **Multi-tenant and secure by default.** Shared database with `tenant_id` on every row, enforced by the engine: every query carries the tenant predicate, proven by a runtime guard and a CI check; composite `(tenant_id, …)` keys keep references inside one tenant. Only the engine touches business tables: one database role, with each component's table access declared in code and checked at run time and in CI.
- **API-first.** Everything in the UI is available through the public, versioned API, plus outbound and inbound webhooks.
- **Ledgers you can rebuild.** Stock and accounting balances are caches derived from append-only ledgers.

## Stack

| Layer          | Technology                                                                     |
| -------------- | ------------------------------------------------------------------------------ |
| Database       | Plain PostgreSQL 17 (built-in queues; only pgcrypto), pgTAP tests              |
| Auth           | BetterAuth sidecar (`apps/auth`), ES256 JWT verified by the API via JWKS       |
| Files          | RustFS (S3-compatible), presigned URLs                                         |
| Backend        | FastAPI engine + worker, Python 3.12, uv workspaces, ruff, mypy strict, pytest |
| Frontend       | React + TypeScript, shadcn/ui, TanStack Query/Table, Zod, Vite, pnpm           |
| Icons          | lucide-react (ISC), the only icon set                                          |
| Charts         | Recharts (MIT), the only plotting library                                      |
| Frontend tests | Vitest + Testing Library + MSW, Playwright for E2E                             |
| AI agents      | MCP server (`erp-mcp`, stdio)                                                  |

## Repository layout

```
apps/
  api/            FastAPI app (core engine, generic API)
  worker/         background worker (outbox, jobs, schedules)
  auth/           BetterAuth sidecar: sign-in, sessions, JWT and JWKS
  web/            React app
  mcp/            MCP server for AI agents
  docs/           Docusaurus site: internal (contributors) and public docs
packages/
  erp-core/       engine: controllers, hooks, errors, storage
  erp-remote-sdk/ SDK for out-of-process (remote) modules
  engine-web/     @justerp/engine: renderer libs, query keys, Zod builder, API client
  ui/             shared shadcn-style components and theme tokens
modules/
  crm/            example business module: manifest, entities, migrations, frontend
  masterdata/     shared reference data (currencies, UOM, countries)
  exchange_rates/ optional daily currency rates from central banks
  labels/         optional label printing (PDF, ZPL)
  webhooks/       optional outbound webhooks
schemas/          JSON schemas for the YAML files of modules
db/               platform migrations, pgTAP tests, the dev Postgres image
tools/
  erp-cli/        `erp` command (modules, tenants, metadata)
  license-check/  dependency license checker
skills/           coding conventions (see below)
```

## Getting started

### Quick start (Docker only)

Everything runs in containers: plain Postgres 17, the platform migrations,
the auth sidecar, API, worker, web app and RustFS.

```bash
cp .env.example .env
```

```bash
docker compose up -d --wait
```

The one-shot `migrate` service applies the platform migrations before the
rest starts. Install the modules and create a tenant through it (the
sidecar is the compose service `auth`, hence `--allow-remote`):

```bash
docker compose run --rm migrate erp modules install --all
```

```bash
docker compose run --rm migrate erp tenant create demo --admin-email admin@example.com --with-sample-data --allow-remote
```

Sign in at http://127.0.0.1:5173 with the printed password. Every port is
configurable in `.env` (`POSTGRES_PORT`, `API_PORT`, `WEB_PORT`,
`RUSTFS_PORT`).

### Development

**Prerequisites:** Docker, [uv](https://docs.astral.sh/uv/) with Python 3.12+ (`uv python install 3.12`), Node.js and pnpm 10.

Start only the database and storage in Docker (Postgres on
`127.0.0.1:55433`, the URLs in `.env.example`) and run the apps from source:

```bash
cp .env.example .env
```

```bash
docker compose up -d --wait db rustfs
```

```bash
uv sync --all-packages --all-groups
```

```bash
pnpm install
```

Apply the platform migrations (`erp db status` lists them; `erp db reset`
recreates a local database). The same command creates and migrates the
sign-in service's own database, `justerp_identity`, next to the main one:

```bash
set -a; . ./.env; set +a; uv run erp db migrate
```

Start the auth sidecar (sign-in, sessions and tokens on port 8001; the web app
forwards `/auth/` to it). It reads its settings from the environment, so export
`.env` first; keep it running in its own terminal:

```bash
set -a; . ./.env; set +a; pnpm --filter @justerp/auth dev
```

Install every module (migrations + metadata sync, in dependency order):

```bash
uv run erp modules install --all
```

Create a demo tenant with a login and sample data. The admin user is
provisioned through the auth sidecar's internal listener (`AUTH_INTERNAL_URL`,
`AUTH_INTERNAL_SECRET` from `.env`); the initial password is printed once (use `--password-stdin` for scripts):

```bash
uv run erp tenant create demo --admin-email admin@example.com --with-sample-data
```

Run everything else with reload and prefixed logs (API + worker + web app;
Ctrl+C stops all of them; the auth sidecar runs separately):

```bash
uv run erp dev
```

Other daily commands:

```bash
uv run erp modules list                  # versions, installed state, enabled tenants
uv run erp modules upgrade --all          # apply new migrations, re-sync metadata
uv run erp tenant enable demo crm         # enable a module (deps first)
uv run erp tenant list                    # all tenants
uv run erp tenant show demo               # modules, users, roles
uv run erp metadata compile --check     # compile every entity for every tenant
```

## Testing

```bash
uv run erp db test
```

```bash
uv run --all-packages --all-groups pytest packages/erp-core/tests packages/erp-remote-sdk/tests apps/api/tests apps/mcp/tests tools/erp-cli/tests -q
```

```bash
pnpm test:unit
```

```bash
pnpm e2e
```

Lint and type checks (all of them: `pnpm lint:all`):

```bash
pnpm lint          # ESLint (strict-type-checked, React, a11y, imports) in every workspace package
pnpm lint:py       # ruff check (select = ALL) and ruff format --check
pnpm format:check  # Prettier over every file type it handles
pnpm lint:files    # sqlfluff, yamllint, shellcheck/actionlint, JSON Schema metaschema check
```

```bash
uv run mypy packages/erp-core   # mypy strict, one scope at a time as CI runs it
pnpm typecheck
```

Rule choices live in `eslint.config.js`, `pyproject.toml` (`[tool.ruff]`), `.sqlfluff` and `.yamllint.yaml`, each ignore with its reason. Pre-existing Python findings that need a refactor are listed per file in `ruff-baseline.toml`: that list only shrinks, so fix what you touch and delete the entry.

Database rules: migrations are **forward-only** (never edit an applied file) and must follow the expand/contract rule so the previous release keeps working during upgrades (`ARCHITECTURE.md` §9.6).

## CI

- **Pull requests** (`.github/workflows/ci.yml`) test only what a PR affects. [`tools/ci/scopes.py`](https://github.com/Gepsonka/JustERP/blob/master/tools/ci/scopes.py) maps the changed files to scopes in [`tools/ci/scopes.toml`](https://github.com/Gepsonka/JustERP/blob/master/tools/ci/scopes.toml): Python packages, frontend packages, business modules, database, end-to-end, licenses and the repository-wide lint job. Everything that depends on a changed scope is retested too; for example, a change to `erp-core` also runs `api`, `worker`, `mcp`, `erp-cli` and the database tests. Business modules in `modules/` are picked up automatically, with the dependencies from their `module.yaml`.
- **Releases** (`.github/workflows/release.yml`) run every scope on a `v*` tag, or on demand.
- The **CI result** job is the one to require in branch protection. It passes when every selected job passed or was skipped.
- Changes to the workflows or to `tools/ci/` run everything. A new package needs an entry in `scopes.toml`.

See which scopes a change would run:

```bash
python3 tools/ci/scopes.py --base origin/master
```

## Kernel and modules

`core` is not a module: it is the registry, the platform itself (sign-in, tenancy, users and invitations, permissions, the metadata engine, themes, settings, audit, the module system). Everything else is an optional module (webhooks, notifications, import and export, CRM, sales, inventory, accounting, ...) chosen per distribution: a named one (`minimal`, `standard`, `crm`), an explicit list, or both, in `justerp.deploy.yaml` or on the command line. Modules that are not listed are not built into the images, not loaded by the API or the worker and not bundled into the web app. A module can use features of other modules without requiring them: when a provider is absent the feature degrades instead of failing (`ARCHITECTURE.md` §9.11 to §9.13).

## Building a module

A module is a folder in `modules/` with a `module.yaml` manifest, entities and their views as Python classes in `definitions/`, permissions and workflows in `metadata/`, SQL `migrations/`, optional Python (controllers, hooks, routes, jobs) and an optional frontend package. `ARCHITECTURE.md` §9 covers the module system, §10 the extension mechanisms, and §25 walks through building a module end to end.

## Deployment

The distribution manifest (`justerp.deploy.yaml`) lists the first-party, custom and third-party modules in a deployment; `erp build` fetches the sources, validates manifests, resolves dependencies, writes `justerp.lock`, and generates the backend/web Docker images, a compose file and Helm values. A Helm chart deploys it to Kubernetes (`ARCHITECTURE.md` §9.8, §21; `apps/docs/internal/adr/0001-distribution-manifest.md`; example in `examples/notes-distribution/`). The web app adapts to phones and can be installed from the browser; native desktop and mobile clients are on the roadmap.

## Dependency license policy

Every third-party dependency (Python and npm, including transitive and dev dependencies) must use one of these licenses:

| Allowed                                                                   | Why                                        |
| ------------------------------------------------------------------------- | ------------------------------------------ |
| **MIT**, **Apache-2.0**                                                   | Core permissive set                        |
| **GPL-2.0 / GPL-3.0** (incl. `-or-later`), **LGPL-2.1 / LGPL-3.0**        | GPL family                                 |
| BSD-2-Clause, BSD-3-Clause, ISC, 0BSD, MIT-0, PSF-2.0, Unlicense, CC0-1.0 | Permissive, equivalent to MIT              |
| MPL-2.0                                                                   | File-level copyleft, no effect on our code |

**Never allowed:** AGPL, SSPL, BUSL, Elastic License, Commons Clause, non-commercial licenses, and anything proprietary or without a license.

- The policy lives in [`license-policy.toml`](https://github.com/Gepsonka/JustERP/blob/master/license-policy.toml). Any other license needs an entry under `[[exceptions]]` with a reason, approved in the PR.
- Check before adding a dependency:

```bash
uv run --all-packages --all-groups python tools/license-check/check_licenses.py
```

- Note: the project is MIT. A GPL-2.0 or GPL-3.0 dependency that is distributed with JustERP (in an image or a bundle) would make that distribution GPL, so call out any new one in the PR; LGPL libraries used as separate libraries are fine. There is none in the tree today.

## Coding conventions

Shared rules live in `skills/`:

- `CLEAN_CODE.md`: language-agnostic rules and ERP invariants
- `FASTAPI.md`: Python via uv, pytest
- `POSTGRES.md`: schema, tenant keys, ledgers, pgTAP
- `REACT.md`: TypeScript and pnpm, Vitest
- `FRONTEND_TESTING.md`: Vitest unit tests and Playwright E2E
- `DOCS.md`: documentation is written in Docusaurus

## Documentation and roadmap

- [`ARCHITECTURE.md`](ARCHITECTURE.md): the full design
- [Roadmap](https://github.com/Gepsonka/JustERP/issues/82) and [milestones](https://github.com/Gepsonka/JustERP/milestones): five phases from proof of concept to ecosystem
- All documentation is written in Docusaurus (`apps/docs`: an internal site for contributors and a public one for users, admins and module developers); see [`skills/DOCS.md`](skills/DOCS.md). The internal site is live (#87); user and admin guides land in #88, module authoring and API reference in #89. Preview locally with `pnpm --filter @justerp/docs start`.

## License

JustERP is released under the [MIT License](https://github.com/Gepsonka/JustERP/blob/master/LICENSE). The kernel and every first-party module are open source under the same license, with no proprietary tier (`ARCHITECTURE.md` §27, ADR 0010); licensing of third-party modules and of the remote module SDK is not decided here.
