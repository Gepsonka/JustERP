---
title: Approval workflows
sidebar_position: 5
---

Tenant Admins can reshape any approval flow for their tenant — add a
review stage, narrow who may move a step, tighten a condition — without
a deploy. The workflow is stored as a tenant customization, so it survives
module upgrades, and it applies to every record of that type for your
tenant only. Other tenants never see it. The module's flow stays the
ceiling: your version may narrow step roles (never add approvers), add
requirement comments and conditions, and add side stages that loop
through one module stage. It may leave a module step out. It may not
replace a condition, add a shortcut between module stages, start records in
another stage, let more roles edit in a stage, unlock a field the module
locks there, or leave out the cancelled stage.

## Opening the designer

In the user menu (Tenant Admins only) choose **Workflows**, then enter
the entity (`module.Entity`, for example `test.Customer`) and **Load**.
The page shows the flow's stages, the steps between them, and a read-only
diagram.

## Stages and steps

- **Stages** have a name, a lifecycle state (draft, submitted,
  cancelled), a badge style, the roles that may edit records sitting in
  the stage (empty means no restriction; tick **Nobody edits in this state** to
  allow steps only), fields locked
  read-only in the stage, and an optional SLA in hours.
- **Steps** move one stage to another for listed roles, with an optional
  condition (for example `doc.total > 100`), an optional comment
  requirement, and an optional event fired on success.
- **Preview** dry-runs your edit against the module flow and reports
  ceiling violations before anything is saved.
- **Save workflow** writes your version; **Reset to default** removes it
  and the module flow applies again.
- **SLA escalation** is automatic: records sitting in a stage past its
  SLA hours emit a `workflow.sla_breached` event (once per record and
  stage) for automations to consume. No emails are sent by the platform.

## Submitting and cancelling

While a record type has a workflow, its steps are the only way to submit a
record. Nobody can go around them with the ordinary submit right, an import
or a bulk change.

- **Submitting.** Give the flow at least one stage with the lifecycle state
  _submitted_. The designer refuses a flow without one if records of this type
  can be submitted.
- **Cancelling.** If the flow has a stage with the lifecycle state
  _cancelled_, only the steps into it cancel a record. Without such a stage,
  everyone with the cancel right can cancel submitted records.
- **Records the system posts.** A purchase receipt or a delivery note posts
  its own stock entry, and closing a fiscal year posts its closing entry. A
  workflow on stock entries or journal entries does not hold these back. The
  audit trail records each one with the reason.
- **Payments.** With a workflow on payment entries, **Register payment** on an
  invoice creates a draft in the first stage and opens it. The invoice stays
  open until the payment is approved. A payment created from a bank statement
  line waits in the same way; match it to the line after the approval.

## Changing a workflow while records exist

Saving a workflow does not change any record:

- A draft that was created before the workflow, or whose stage you removed,
  counts as being in the first stage. Its approval starts over.
- A submitted record in the same position stays submitted. It can only be
  cancelled: by the roles of the flow's cancelling steps if the flow has a
  cancelled stage, otherwise with the ordinary **Cancel**.
- If you remove the workflow, the ordinary Submit and Cancel return.

An operator can list the records whose stage does not match their lifecycle
state. The command changes nothing:

```bash
erp metadata workflow-states --tenant <slug>
```

## When the module's own flow changes

A module upgrade can add a step to the module's flow. Your workflow keeps
working without it. Tenant Admins are told which step is new: in the designer,
under **Overrides** in the Customize dialog, and as a notification if the
Notifications module is enabled. To use the step, open the designer, choose
**Add** next to it and save.

## When a workflow becomes invalid

A module upgrade can make your workflow invalid: it removes a field that one
of your stages locks, or makes the module's own flow stricter, so that yours
would now allow more. Nothing is then approved by accident:

- Records of this type cannot be submitted, cancelled or moved. The message
  says what is wrong. Drafts can still be edited, under the rules of their
  stage.
- Tenant Admins see the reason in the workflow designer, under **Overrides** in
  the Customize dialog, and as a notification if the Notifications module is
  enabled. The operator sees it in the output of `erp modules upgrade`.
- To repair it, correct the workflow in the designer and save, or choose
  **Reset to default**. The steps work again at once.

Your custom fields count as fields, so a stage can lock them. A custom field
that a stage locks cannot be deleted until you remove the lock.
