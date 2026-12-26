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
same rules, then ceiling-checked (`check_workflow_ceiling`: the transitions
it shares with the module keep their target, have the same or fewer roles, keep
`require_comment` and the condition or tighten it; no new paths between module
states; added states only as side states of one module state with its docstatus;
`edit_roles` within the module's and every `read_only` lock kept, for side
states measured against the state they hang on; the same initial state; a
cancelled state if the module has one), then
`read_only` fields checked against the compiled fields, the tenant's custom
fields included. The effective
workflow rides on `CompiledEntity.workflow`, so the fingerprint/ETag
moves on tenant workflow writes with no metadata-version bump.

## Transitions

`POST .../actions/{action}` resolves `submit`, `cancel` and `amend` to the
document actions, so no transition may have one of these names, nor a `/`
in its name, which would never reach the route; any other
action looks up a workflow transition by name. One name may leave several
states: the document's state picks the transition. The handler
checks, in this order, the `write` grant (owner-blind) plus row
visibility, role intersection (403), optimistic lock (409), state match
(400), the module's `before_transition` hooks, condition (400) and
`require_comment` (400, stored through the comments), then UPDATEs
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

## Only transitions move a document

While an entity has an active workflow, `docstatus` and `workflow_state`
change only through its transitions (#410). Two layers hold this:

1. **The kernel's write hook** is the guarantee.
   `erp_core.kernel.document_guards` calls `check_workflow_moves`
   (`erp_core.kernel._workflow_moves`) for every insert, update and upsert
   of an entity table, raw writes included. A row that changes either column
   is refused unless the engine declared exactly that move (tenant, entity,
   document, target `docstatus` and state) with `workflow_move`. A new row
   must be a draft in the initial state, or without a state. The only caller
   of `workflow_move` is `_move_document` in `resource/lifecycle.py`, which
   writes both columns together. The module is private, so the import guard
   keeps modules from declaring a move.
2. **The API** refuses earlier with an answer a person can use. After the
   rights and the version, `submit` of a draft answers `400` with code
   `workflow_action_required` and the caller's open transitions in
   `details.workflow_actions`; `workflow_no_action` when there are none. A
   transition is listed only if the caller has the `write` right, one of its
   roles and a met condition. A document that is no draft answers that it is
   already submitted or cancelled.

An entity loaded without a workflow declares no move. If a workflow is
activated while its plain submit is running, the kernel refuses the write.

**Cancel.** A workflow with a cancelled state has a transition into it (every
state is reachable), so the plain cancel is refused like the plain submit,
from every state. A workflow without one leaves the plain cancel to the
`cancel` right; the document ends with `docstatus` 2 and no
`workflow_state`. The shipped purchase order workflow has **Cancel** for the
Purchase Manager, so orders are cancelled only that way. A workflow made in
the designer without a cancelled stage keeps the plain Cancel.

**Submit** has no such exception, so a workflow whose states are all drafts
could never submit a document. It is refused for an entity that can be
submitted (`require_submitted_state`), in module metadata, the designer and
configuration files.

**Amend** needs the `create` right, as without a workflow, and the new draft
starts in the initial state: the approval of the original does not carry
over.

**System code.** `submit_document` and `cancel_document` of the module SDK
take `skip_workflow="<reason>"`. It is for a document the system derives from
one that already passed its own controls. The document takes the first listed
state with the new `docstatus`. The audit trail gets a row with the action
`workflow_skip` (reason, action, from and to state), and the event carries
`workflow_skipped`. The caller's `submit` or `cancel` right still applies. No
route passes the option, and `tools/ci/check_module_imports.py` refuses any
value but a literal, and `**` spreads on the two calls, in module sources. Its uses today:

| Where                         | Document      | Why                                                      |
| ----------------------------- | ------------- | -------------------------------------------------------- |
| Purchasing: receipt submit    | Stock entry   | It repeats the quantities of the submitted receipt       |
| Purchasing: receipt cancel    | Stock entry   | The receipt and its stock must be reversed together      |
| Sales: delivery note submit   | Stock entry   | It repeats the quantities of the submitted delivery note |
| Sales: delivery note cancel   | Stock entry   | The note and its stock must be reversed together         |
| Accounting: fiscal year close | Journal entry | The closing entry is computed from the ledger            |
| Accounting: year reopen       | Journal entry | It undoes the closing entry the year close posted        |

Registering a payment for an invoice or a bank statement line does **not**
use it: a person enters that payment, so a workflow on payment entries
applies. The request then leaves the payment as a draft in the initial state.

## When a workflow changes while documents exist

Saving, resetting or upgrading a workflow never touches documents.
`place_in_workflow` decides where each one stands: its stored state counts
only while the workflow has that state with the document's `docstatus`.

| Document                                | Without a place in the workflow                                                                                                                        |
| --------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Draft (older, or its state is gone)     | Is in the initial state: its edit rights apply and the approval starts over                                                                            |
| Submitted (older, or its state is gone) | Takes only the transitions into a cancelled state, from any state, with their roles and conditions; the plain cancel if the workflow has no such state |
| Cancelled                               | Stays as it is; amending it starts in the initial state                                                                                                |

With the workflow gone, the plain actions are back. They clear a
`workflow_state` that was left, so it cannot disagree if a workflow returns.

`erp metadata workflow-states [--tenant <slug>]` lists the documents whose
`docstatus` and state disagree, and exits with 1 if there are any. It only
reads. That includes documents the plain submit moved before #410
(`docstatus` 1 in a draft state). To repair one, cancel it through the
workflow and amend it, so the new draft is approved properly.

## Tenant customizations

`GET/PUT/DELETE /api/v1/meta/{entity}/workflow` (Tenant Admin for
writes) plus `customizations/preview` with `kind: workflow` (dry-runs
shape + ceiling). One row per entity (upsert); reset deletes it. Orphans:
the row dies with its entity, and is flagged with the reason while the
compiler finds the workflow invalid.

`check_tenant_workflow` is the one definition of a valid tenant workflow. The
compiler, the designer's endpoints and configuration as code all call it.

### Steps the module has and the copy lacks

A missing module step makes nothing looser, so it never blocks: every later
step of a shipped workflow would otherwise stop the tenants with a copy.
`offered_steps` lists the missing ones in `CompiledEntity.workflow_offers`. The
designer adds one with the states it connects. `erp metadata compile` prints
them as `NOTE`.

`ensure_modules` compares the module workflows before and after its sync
(`load_module_steps`, `announce_new_steps`). A step that is new is printed and
emitted as `core.workflow_steps_offered` once, for each tenant whose valid copy
lacks it. A step an administrator left out on purpose is not announced again.

## An invalid workflow

A tenant's workflow can become invalid after it was saved: an upgrade removed
a field it locks, or made the module workflow, its ceiling, stricter. It then
fails closed (#424):

- `_compile_workflow` keeps the workflow and sets
  `CompiledEntity.workflow_problem`, a `LocalizedText`: catalog messages
  (`workflow.problem.*`) that the API and the notification put into the
  reader's language. The rest of the entity compiles.
- Submit, cancel and every transition answer `400` with code
  `workflow_invalid`, the problem, and who can fix it. The kernel's write hook
  treats the entity as one with a workflow, so raw writes are refused too.
  Only `skip_workflow` still works: those documents never take the workflow.
- Edits follow the `edit_roles` and `read_only` of the stored states. If the
  definition cannot even be normalized, `salvage_workflow` reads what it can;
  a state whose roles or field locks are unreadable is locked for everyone.
- `erp modules upgrade` prints `APPROVALS BLOCKED`, flags the row and emits
  `core.workflow_invalid` once. The notifications module turns that into an
  in-app message to every Tenant Admin, in the company's language. `GET .../workflow` and
  `GET .../orphans` report the problem without waiting for the flag.
- Deleting a custom field that a state locks is refused.
- A configuration file with a workflow that is invalid in the target tenant
  fails its layer. It is not skipped like other items without a target.

## SLA job

`core.workflow_sla` (hourly, `apps/worker/.../workflow_sla.py`) scans
each effective workflow's `sla_hours` states per tenant, using
`modified_at` as the state-entry time (every transition bumps it), and
emits `{entity}.workflow.sla_breached` once per (tenant, entity,
document, state) via `core.workflow_sla_breach` (insert-before-emit, so
retries never double-emit). Events only — notifications stay an optional
module.
