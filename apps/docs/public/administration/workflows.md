---
title: Approval workflows
sidebar_position: 5
---

Tenant Admins can reshape any approval flow for their tenant — add a
review stage, add approvers, tighten who may move a step — without a
deploy. The workflow is stored as a tenant customization, so it survives
module upgrades, and it applies to every record of that type for your
tenant only. Other tenants never see it. The module's flow stays the
ceiling: your version may add states and roles and tighten steps, but it
may never remove a module step, drop a module stage, or loosen a rule.

## Opening the designer

In the user menu (Tenant Admins only) choose **Workflows**, then enter
the entity (`module.Entity`, for example `test.Customer`) and **Load**.
The page shows the flow's stages, the steps between them, and a read-only
diagram.

## Stages and steps

- **Stages** have a name, a lifecycle state (draft, submitted,
  cancelled), a badge style, the roles that may edit records sitting in
  the stage (empty locks the stage to transitions only), fields locked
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

## Upgrades

When a module upgrade removes a stage your workflow still uses, or a
field your workflow locks, the customization is flagged orphaned (see
[Customizing forms](customizing-forms.md)): it keeps working on your
existing definition until you re-point or reset it.
