---
title: Contributing to JustERP
sidebar_position: 1
---

This guide takes you from a fresh clone to a green test run. It covers only
building **JustERP itself** (the platform in this repository). If you want to
build a _module_ in its own repository, read
[ARCHITECTURE.md §9.10](/root/ARCHITECTURE#910-module-development-environment-erp-dev-erp-test)
(`erp dev` / `erp test` from a module checkout) after working through this guide.

Start with the [architecture index](../architecture.md) and the
[runbooks](../runbooks/migrations.md); the full design is in
[`ARCHITECTURE.md`](/root/ARCHITECTURE) (§21 is this guide's upstream source).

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
[Conventions](conventions.md) if your agent setup does not provide them; the
filenames below are relative to the repo root.

## Setup: clone to green

```bash
git clone <justerp-url> && cd justerp
cp .env.example .env
```

Start Postgres, Auth, Storage and Realtime **(not run here)**:

```bash
supabase start
supabase migration up --local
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

Create a demo tenant with a login and sample data **(not run here)**:

```bash
uv run erp tenant create demo --admin-email admin@example.com --with-sample-data
```

Run everything with reload and prefixed logs (API + worker + web app;
Ctrl+C stops all of them) **(not run here)**:

```bash
uv run erp dev
```

## Daily commands

Other daily commands (all verified via `erp --help`; reads are safe without
a database, the rest need one):

```bash
uv run erp modules list                  # versions, installed state, enabled tenants
uv run erp modules upgrade --all         # new migrations + re-sync metadata
uv run erp tenant enable demo crm        # enable a module (dependencies first)
uv run erp tenant list                   # all tenants
uv run erp tenant show demo              # one tenant: modules, users, roles
uv run erp metadata compile --check      # compile every entity for every tenant
```

Continue with [Testing](testing.md).
