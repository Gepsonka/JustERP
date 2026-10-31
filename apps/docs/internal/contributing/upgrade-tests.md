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
`supabase/**`, or the tool itself (see [CI scopes](ci-scopes.md)).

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
  library only): exports the module set from a previous git ref with
  `git archive` into a temp directory — the working tree is never touched.
  With no `v*` tag yet it prints `no previous release to upgrade from` and
  succeeds, so the job stays green until the first release.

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
supabase db start && supabase migration up --local
uv run --project tools/ci pytest tools/ci/tests/ -q   # snapshot + from-ref + scopes
uv run pytest -m db packages/erp-core/tests/test_module_upgrade.py -q
uv run python tools/ci/upgrade_snapshot.py --out /tmp/upgrade-snapshot.json
python3 tools/ci/upgrade_from_ref.py --out-dir /tmp/prev-release
```

## How to read a failing diff

The failure prints one unified diff per changed `(tenant, entity)` key, with
`-`/`+` lines for removed/added canonical JSON, followed by the
expected-diff violations. Volatile keys (ids, timestamps, etags, versions)
are stripped before comparison, so a diff always means a real metadata
change: either extend the expected-diff list (additive upgrade) or fix the
upgrade (unexpected orphan, collision, or dropped customization).
