---
title: Upgrade tests
sidebar_position: 8
---

The `upgrade` CI job (issue #42, [§22](/root/ARCHITECTURE#22-testing-strategy))
proves that a module upgrade keeps tenant customizations working: it installs
scratch modules at v1, adds **every** customization kind on two tenants,
upgrades to v2 through the real module upgrade path, and compares the compiled
metadata before and after. It runs on every release branch (`release.yml` on
`v*` tags, `release/**` branches, and manual dispatch) and on any PR that
touches `packages/erp-core/**`, `tools/erp-cli/**`, `modules/**`,
`db/**`, or the tool itself (see [CI scopes](ci-scopes.md)).

## What is covered

- **Fixture** (`packages/erp-core/tests/upgrade_fixtures.py`): builders for
  all 11 registry kinds (`CUSTOMIZATION_KINDS`) plus the extra `view_patch`
  rows that exercise the orphan path. `test_upgrade_fixtures.py` asserts the
  fixture covers every kind, so a new registry kind fails the suite until the
  fixture grows a builder for it.
- **Scenarios** (`packages/erp-core/tests/test_module_upgrade.py`, needs a
  live database):
  1. Additive upgrade (new field, new view layout item, new checksummed
     migration): every customization still applies; the before/after
     snapshot diff matches the reviewable expected-diff list exactly.
  2. Rename/remove: a customization pointing at a dropped field or view
     becomes an orphan, is reported by orphan detection, the tenant keeps
     working, and the compiled entity stays valid.
  3. Name collision: the upgrade adds a base field with the same name as a
     tenant custom field. The compiler fails loud, naming the field — no
     silent overwrite (see [Runbook: module install and
     upgrade](../runbooks/modules.md#upgrade)).
  4. Tightening: a base that tightens onto a tenant's tighten still
     compiles; a loosening is refused by the tighten-only rule, naming the
     property.
  5. Idempotence and checksums: re-running the upgrade applies nothing; a
     modified (checksum-mismatched) already-applied migration is refused.
- **Snapshot tool** (`tools/ci/upgrade_snapshot.py`, standard library plus
  `erp_core`): compiles and snapshots every entity for every tenant as
  canonical JSON (volatile keys such as ids and timestamps stripped),
  diffs two snapshots with a readable unified diff, and checks the diff
  against an explicit expected-diff list. It also runs
  `erp metadata compile --check`-style on a real database.
- **Previous-release mode** (`tools/ci/upgrade_from_ref.py`, standard
  library plus `erp_core` on the database path): resolves the newest `v*`
  tag (or an explicit `--from-ref`), exports it with `git archive` into
  a temp directory — the working tree is never touched — then really
  upgrades. The old side runs the **old tree's own code**: its locked
  environment is built with `uv sync` (needs `uv` plus network or a warm
  cache; a clear error names the missing piece), its modules are installed
  at their old versions with its own `erp modules install --all` in a
  subprocess against the scratch database, and its own `erp_core` compiles
  the before-snapshot (the checked-out compiler may read columns the old
  schema lacks). Fixture writes only set columns that exist
  (introspected from `information_schema`), so old schemas are accepted.
  Then the same database moves to this checkout (new platform migrations
  plus the real module upgrade path) and is snapshotted again. The
  before/after diff is gated by `check_release_diff()`: only expected
  per-entity lines and orphaned entities pass. With no `v*` tag yet it
  prints `no previous release to upgrade from` and succeeds, so the job
  stays green until the first release. `test_previous_release_flow.py`
  covers the whole flow against a two-commit temp git repo.

## How to add a customization kind

1. Add a builder branch in `upgrade_payload_for_kind()` and, if the kind
   targets views as well as entities, a row in `upgrade_customizations_for()`.
2. Run `uv run --project packages/erp-core pytest
packages/erp-core/tests/test_upgrade_fixtures.py -q` — it fails until the
   new kind is covered and every payload validates.

## How to add an upgrade scenario

1. Add a test to `test_module_upgrade.py` using the `scratch_upgrade`
   fixture (v1 plus all kinds on two tenants, unique names per run,
   self-cleaning) and `_upgrade_to()` for the v1 → v2 step.
2. Snapshot with `_snapshot_all()` before and after, and gate the diff with
   `snap.expected_diff_allows()` so the PR shows exactly which documents
   changed.
3. Keep the suite concurrency-safe: unique module/tenant names per run,
   never reset the shared database.

## How to run locally

```bash
docker compose up -d --wait db && uv run erp db migrate   # DATABASE_URL from .env
uv run --project tools/ci pytest tools/ci/tests/ -q   # snapshot + from-ref + scopes
uv run pytest -m db packages/erp-core/tests/test_module_upgrade.py -q
uv run pytest -m db packages/erp-core/tests/test_previous_release_flow.py -q
uv run python tools/ci/upgrade_snapshot.py --out /tmp/upgrade-snapshot.json
uv run python tools/ci/upgrade_from_ref.py \
  --database-url postgresql://postgres:postgres@127.0.0.1:55433/justerp \
  --out-dir /tmp/prev-release
```

Without a `v*` tag the last command prints `no previous release to upgrade
from` and succeeds; otherwise it runs the full old-install -> customize ->
upgrade -> compare flow on a scratch database named `uprel_<random>` (always
dropped afterwards, never the shared dev database). Point it at history with
`--from-ref <tag-or-sha>` and at release notes with `--expected-diff
<file.json>`. Each entry maps an entity key either to the exact expected
diff body lines, or to a mapping with `lines`, a `reason` naming the change
(e.g. the migration and issue, such as 0023 / #37), and an optional
`when_new_migrations` scope: the entry only applies when one of those
platform files is newly applied, so one file covers many release ranges.
File headers (`---`/`+++`, which carry the random tenant id) are ignored
when comparing, so one entry covers every tenant. Absent or `{}` means the
snapshots must match exactly apart from reported orphans. An in-scope
entry whose diff no longer occurs fails the run, so stale entries cannot
rot silently. On success the temp export (including the old env) is
removed; on failure it is kept and its path printed for debugging.

## How to read a failing diff

The failure prints one unified diff per changed `(tenant, entity)` key, with
`-`/`+` lines for removed/added canonical JSON, followed by the
expected-diff violations. Volatile keys (ids, timestamps, etags, versions)
are stripped before comparison, so a diff always means a real metadata
change: either extend the expected-diff list (additive upgrade) or fix the
upgrade (unexpected orphan, collision, or dropped customization).

## Limits

- Scratch databases need no shim: the platform migrations create
  everything they use on plain Postgres (the `extensions` schema for
  pgcrypto; the identity tables live in the separate identity database
  `erp db migrate` creates next to the scratch one). Platform files run
  unmodified.
- The old side needs `uv` plus network or a warm cache: the old ref's
  locked environment is built with `uv sync --frozen --all-packages
--all-groups` (workspace members included, like the repo's own sync)
  before its installer and snapshotter run. The old ref must be new
  enough to carry the pieces the flow uses: a uv workspace with an `erp`
  script (`tools/erp-cli`), `modules/`, `schemas/`, and
  `db/migrations/`. Older refs fail fast with the sync/install
  error naming the ref.
- Engine connections go through the tenant-scoped connection, so the
  compile runs the same tenant-scoped queries (and the same tenant SQL
  guard) as production and never mixes tenants' customizations into one
  document. Every connection uses the scratch database's one URL (issue
  #362). The old before-snapshot connects the same way with the old code;
  trees from before #362 read `ENGINE_DATABASE_URL`, so the flow sets it
  to the same URL for them.
- The flow binds the fixture to the first active form+list entity it finds
  and skips `naming_override` when that entity has no naming rule.
- A new release that removes a view element the fixture patches fails loud
  (by design, §8 — see the modules runbook), while removed fields and views
  orphan and are reported.
