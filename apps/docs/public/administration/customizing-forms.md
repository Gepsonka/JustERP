---
title: Customizing forms
sidebar_position: 2
---

Tenant Admins can rearrange any record form for their tenant — move fields
between sections, hide fields they never use, and rename labels — without a
deploy. The layout is stored as a tenant customization, so it survives
module upgrades, and it applies to every record of that type for your tenant
only. Other tenants never see it.

## Opening Customize

On any record form or list, choose the **Customize** button (visible to
Tenant Admins only). Besides the field tabs described in
[Custom fields](custom-fields.md), the dialog has two more tabs:

- **Layout** — the form layout editor for the current view.
- **Overrides** — per-field property overrides and orphaned
  customizations (see below).

## Rearranging the form

The **Layout** tab shows every section of the form and the fields inside
it. You can:

- **Move a field** — focus it and use the arrow keys, drag it with the
  mouse, or pick another section from its **Move to** control. Sections
  themselves can be moved up and down the same way.
- **Hide a field** — hidden fields stay on the form definition but are not
  shown. Unhide them any time from the same control.
- **Rename a label** — the new label applies to this form's layout only
  (the shared field definition keeps its own label).

A live preview next to the editor shows the form as records will render it.
Choose **Save layout** to write the change as one form-layout
customization, or **Reset to default** to remove your tenant's layout
changes for this view and go back to the module's layout.

## Keyboard use

Every field row is focusable: **arrow keys** move the focused field within
its section (announced to screen readers), and every action — move, hide,
rename, save, reset — is a labelled button or form control. Drag-and-drop
is an enhancement on top of the same operations, never the only way.

## Small screens

The editor is desktop-first: on a narrow phone screen the Layout tab shows
a read-only list of the current layout instead of the editing controls, so
the page never breaks or traps touch input. Rearranging is a desktop task.

## Field overrides and orphans

The **Overrides** tab lists the record type's standard fields. For each
field you can change what the layer rules allow a tenant to change —
making an optional field required, hiding it from lists or filters,
renaming its label, or setting a default — and nothing else. Properties a
tenant may not change (for example loosening a field the module marks
required) are shown locked, with the reason.

Below the fields, **orphaned customizations** lists layout and override
changes whose target disappeared after a module upgrade (for example a
field the new module version removed). Each orphan can be **discarded** or
**re-pointed** to a live field or view, so a stale customization never
blocks the form.
