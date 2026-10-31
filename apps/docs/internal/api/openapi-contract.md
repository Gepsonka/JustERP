---
title: "OpenAPI contract"
---

# OpenAPI contract (issue #104, slice 1)

How the versioned public API contract works and how to evolve it without
breaking clients. User-facing rules (versioning, deprecation policy, error
envelope, idempotency, rate limits, field selection, ETag) live in the
[public API conventions](/api/conventions); this page is the
contributor mechanics.

## Pieces

| Artifact                                                   | Purpose                                                                                      |
| ---------------------------------------------------------- | -------------------------------------------------------------------------------------------- |
| `apps/api/openapi/openapi.v1.json`                         | Canonical tenant-agnostic snapshot: `create_app().openapi()` with sorted keys. The contract. |
| `apps/api/openapi/CHANGELOG.md`                            | Human log of contract versions; every version bump adds an entry.                            |
| `apps/api/openapi/ui_allowlist.json`                       | Justified exceptions to "every UI call maps to a documented operation" (starts empty).       |
| `apps/api/scripts/dump_openapi.py`                         | Regenerate (`--write`, the default) or verify (`--check`) the snapshot. No database needed.  |
| `tools/ci/openapi_diff.py`                                 | Breaking/non-breaking classifier between two documents; the version-bump gate. Stdlib only.  |
| `apps/api/tests/test_openapi_snapshot.py`                  | Fails when the live document drifts from the snapshot.                                       |
| `apps/api/tests/test_ui_api_contract.py`                   | Fails when a UI call has no documented operation (unless allowlisted with a reason).         |
| `tools/ci/tests/test_openapi_diff.py`                      | Unit tests for the classifier and the gate exit codes.                                       |
| `openapi-contract` CI scope + `openapi` job in `tests.yml` | Snapshot `--check`, diff-tool tests, and the base-vs-head version-bump gate on PRs.          |

## Regenerate the snapshot

Any route change (new endpoint, new parameter, changed schema) changes the
live document, so the snapshot test fails until the snapshot is
regenerated. Regenerating is one command by design — other tickets' route
additions flow through it:

```bash
uv run --all-packages --all-groups python apps/api/scripts/dump_openapi.py
```

Verify without writing:

```bash
uv run --all-packages --all-groups python apps/api/scripts/dump_openapi.py --check
```

Commit the regenerated `openapi.v1.json` in the same PR as the route
change, so the snapshot diff on the PR shows exactly what the API change
means for clients. When asked to merge master, keep both sides' intent:
regenerate after resolving conflicts rather than hand-editing the JSON.

## The breaking-change gate

On PRs, the `openapi` CI job diffs the snapshot at the PR base against the
snapshot at the head:

```bash
python3 tools/ci/openapi_diff.py \
  --base /tmp/openapi-base.json \
  --head apps/api/openapi/openapi.v1.json \
  --require-version-bump-on-breaking
```

Breaking (fails without a version bump): removed path or method, removed
schema or field, a field that became required, a type change, a removed
enum value, a removed response status, a new required parameter (or a
removed / newly-required one), a request body that became required.
Non-breaking: additions (paths, methods, optional fields/parameters,
response statuses, enum values), fields/parameters/bodies that became
optional, and documentation-only edits (descriptions, examples, defaults
are stripped before comparing).

## Bump the version

When the gate reports breaking changes the PR intends:

1. Bump `info.version` in `create_app()` (`apps/api/src/erp_api/main.py`) —
   the snapshot records it on the next regenerate.
2. Add a `CHANGELOG.md` entry describing what broke and the migration path.
3. Regenerate the snapshot and commit all three together.

Cosmetic-only diffs need no bump. When in doubt, keep the old field
alongside the new one for a deprecation period instead of renaming —
renames surface as remove + add, which is breaking.
