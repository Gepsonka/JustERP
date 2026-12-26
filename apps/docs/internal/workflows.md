---
title: "Workflow engine"
---

# Workflow engine

How approval flows move documents (normative contract: `ARCHITECTURE.md`
§16; code: `packages/erp-core/src/erp_core/metadata/workflows.py`,
`apps/api/src/erp_api/resource/lifecycle.py`, `apps/worker/src/erp_worker/workflow_sla.py`).

## Definition and sync

Module workflows ship in `metadata/workflows/*.yaml` (schema:
`schemas/workflow.schema.json`) and sync into `meta.workflow` (one row
per entity; migrations 0043 (tables), 0044 (trigger repair), 0045 (grants). Sync
validates the schema plus the semantic rules: unique state names, known
transition endpoints, no duplicate `(from, name)`, every state reachable
from the initial draft state, initial docstatus 0, conditions that parse
in the safe expression language, and docstatus moves limited to
draft-to-draft, draft-to-submitted and submitted-to-cancelled (the moves
submit/cancel semantics allow). A `meta.workflow` write publishes
`meta_changed` after commit like every other compilation input
(`erp_core.kernel.meta_changed`).

## Compilation

`get_compiled_entity` reads the module row (tolerating a missing table
on old databases) and passes it to `compile_entity_document`, which
merges the tenant's latest `workflow` customization: validated with the
same rules, then ceiling-checked (`check_workflow_ceiling` — base
transitions stay with the same target, narrowed-or-equal roles, kept
`require_comment`, added-or-AND-tightened conditions, no new paths
between module states, added states only as side states of one module
state with matching docstatus), then
`read_only` fields checked against the compiled fields. The effective
workflow rides on `CompiledEntity.workflow`, so the fingerprint/ETag
moves on tenant workflow writes with no metadata-version bump.

## Transitions

`POST .../actions/{action}` resolves `submit`/`cancel`/`amend` as before;
any other action looks up a workflow transition by name. The handler
checks, in this order, the `write` grant (owner-blind) plus row
visibility, role intersection (403), optimistic lock (409), state match
(400), condition (400) and `require_comment` (400, stored through the
comments), then UPDATEs
`docstatus` + `workflow_state` (+1 version) and emits
`{entity}.workflow.transition`, `{entity}.workflow.{state}`, plus
`{entity}.submitted`/`cancelled` and `on_success` when they apply.
Docstatus moves dispatch `before_submit`/`on_submit` (0→1) or
`before_cancel`/`on_cancel` (1→2) through the same code path as
submit/cancel.

The order matters (#404). Roles come first, so a caller who may not take
the transition learns neither the state nor the version. The version
comes before the state: the loser of a race may load the document the
winner already moved on, and must get the `409` with `current_version`,
not a `400` about the new state. A missing or malformed `version` is not
an outdated one; it is reported after the state check.

`workflow_state` is engine-managed: create, PATCH and import reject it
explicitly (the write model would also refuse the unknown field), and new
documents start in the initial state. Per-state edit rights
(`edit_roles` omitted = no restriction, `[]` = transitions only) and
`read_only` locks run in `patch_document` before any write.

The kernel's lifecycle rule (`erp_core.kernel.document_guards`, a write
hook) allows `workflow_state` next to `docstatus` on submitted/cancelled
rows, since both are engine-owned lifecycle state.

## Tenant customizations

`GET/PUT/DELETE /api/v1/meta/{entity}/workflow` (Tenant Admin for
writes) plus `customizations/preview` with `kind: workflow` (dry-runs
shape + ceiling). One row per entity (upsert); reset deletes it. Orphans:
the row dies with its entity; payload-internal drift (a transition
endpoint missing from the payload's own states, or a `read_only` field a
module upgrade removed) flags the row orphaned with the reason, like
other kinds.

## SLA job

`core.workflow_sla` (hourly, `apps/worker/.../workflow_sla.py`) scans
each effective workflow's `sla_hours` states per tenant, using
`modified_at` as the state-entry time (every transition bumps it), and
emits `{entity}.workflow.sla_breached` once per (tenant, entity,
document, state) via `core.workflow_sla_breach` (insert-before-emit, so
retries never double-emit). Events only — notifications stay an optional
module.
