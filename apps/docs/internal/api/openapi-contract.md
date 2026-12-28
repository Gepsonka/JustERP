---
title: "OpenAPI contract"
---

# OpenAPI contract (issues #104 and #221)

How the versioned public API contract works and how to evolve it without
breaking clients. User-facing rules (versioning, deprecation policy, error
envelope, idempotency, rate limits, field selection, ETag) live in the
[public API conventions](/api/conventions); this page is the
contributor mechanics.

## Pieces

| Artifact                                                   | Purpose                                                                                                              |
| ---------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------- |
| `apps/api/openapi/kernel.v1.json`                          | Kernel-only snapshot (no module routers): the kernel contract.                                                       |
| `apps/api/openapi/modules/<name>.json`                     | One snapshot and version per module with routes (`info.version` and `x-module-version` from the manifest `version`). |
| `apps/api/openapi/openapi.v1.json`                         | Merged document (kernel + every installed module): what the UI-to-API contract test reads.                           |
| `apps/api/openapi/CHANGELOG.md`                            | Human log of kernel versions; every kernel bump adds an entry.                                                       |
| `apps/api/openapi/modules/CHANGELOG.md`                    | Per-module sections; every module bump adds an entry under its section.                                              |
| `apps/api/openapi/ui_allowlist.json`                       | Justified exceptions to "every UI call maps to a documented operation" (starts empty).                               |
| `apps/api/scripts/dump_openapi.py`                         | Regenerate or verify (`--check`) one target (`kernel`, `module:<name>`, `merged`) or all. No database needed.        |
| `tools/ci/openapi_diff.py`                                 | Breaking/non-breaking classifier between two documents; the version-bump gate. Stdlib only.                          |
| `apps/api/tests/openapi_split_targets_test.py`             | Freshness, split exactness, kernel byte-identity across distributions, and the enable refusal.                       |
| `apps/api/tests/test_openapi_snapshot.py`                  | Fails when the live merged document drifts from the snapshot.                                                        |
| `apps/api/tests/test_ui_api_contract.py`                   | Fails when a UI call has no documented operation in the merged snapshot (unless allowlisted).                        |
| `tools/ci/tests/test_openapi_diff.py`                      | Unit tests for the classifier, the exit codes, and `--target`.                                                       |
| `openapi-contract` CI scope + `openapi` job in `tests.yml` | Snapshot `--check` (all targets), diff-tool tests, and the base-vs-head gate run once per target.                    |

## Regenerate the snapshots

Any route change (new endpoint, new parameter, changed schema) changes a
live document, so a snapshot test fails until the snapshots are
regenerated. Regenerating is one command by design — other tickets' route
additions flow through it:

```bash
uv run --all-packages --all-groups python apps/api/scripts/dump_openapi.py
```

Verify without writing:

```bash
uv run --all-packages --all-groups python apps/api/scripts/dump_openapi.py --check
```

Regenerate (or verify) a single target:

```bash
uv run --all-packages --all-groups python apps/api/scripts/dump_openapi.py --target kernel
uv run --all-packages --all-groups python apps/api/scripts/dump_openapi.py --target module:webhooks --check
```

Commit the regenerated snapshots in the same PR as the route
change, so the snapshot diff on the PR shows exactly what the API change
means for clients. When asked to merge master, keep both sides' intent:
regenerate after resolving conflicts rather than hand-editing the JSON.

## The per-target breaking-change gate

On PRs, the `openapi` CI job diffs the snapshots at the PR base against
the snapshots at the head — kernel, merged, and every
`modules/<name>.json` — requiring an `info.version` bump for each target
with breaking changes:

```bash
python3 tools/ci/openapi_diff.py \
  --base /tmp/kernel-base.json \
  --head apps/api/openapi/kernel.v1.json \
  --target kernel \
  --require-version-bump-on-breaking
python3 tools/ci/openapi_diff.py \
  --base /tmp/webhooks-base.json \
  --head apps/api/openapi/modules/webhooks.json \
  --target module:webhooks \
  --require-version-bump-on-breaking
```

The merged document contains the modules' paths and schemas but has the
kernel's version, which a module change must not raise. So its check also gets
the snapshots of both states (`/tmp/base` is laid out like `apps/api/openapi`):

```bash
python3 tools/ci/openapi_diff.py \
  --base /tmp/base/openapi.v1.json \
  --head apps/api/openapi/openapi.v1.json \
  --base-snapshots /tmp/base \
  --head-snapshots apps/api/openapi \
  --require-version-bump-on-breaking
```

It accepts a break in a path or schema that exactly one module has, in both
states together, when that module's version was raised. It still fails for a
break in a kernel path or schema, in a schema that a second module or the
kernel has too, and in a module whose version stayed the same.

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

1. Kernel break: bump `info.version` in `create_app()`
   (`apps/api/src/erp_api/main.py`) and add a `CHANGELOG.md` entry.
   Module break: bump that module's manifest `version`
   (`modules/<name>/module.yaml`) and add an entry under its section in
   `modules/CHANGELOG.md` — never the kernel version.
2. Regenerate that target's snapshot and commit all three together.

Excluding a module changes neither the kernel snapshot nor the kernel
version: the kernel document is built with no module routers, and
`openapi_split_targets_test.py` dumps it from different installed-module
sets and compares the bytes.

Cosmetic-only diffs need no bump. When in doubt, keep the old field
alongside the new one for a deprecation period instead of renaming —
renames surface as remove + add, which is breaking.
