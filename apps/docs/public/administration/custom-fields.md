---
title: Custom fields
sidebar_position: 1
---

Tenant Admins can add fields to any customizable record type without a
deploy. A custom field appears in the record form, in list columns (when
list visibility is on), in the filter bar, and in API responses — all at
once, for your tenant only. Other tenants never see it.

## Opening Customize

On any list, choose the **Customize** button (visible to Tenant Admins
only). The dialog has four tabs:

- **Add field** — the create form (or the edit form when you are editing
  an existing field).
- **Fields (N)** — your tenant's custom fields for this record type, with
  edit and deactivate actions.
- **Layout** — rearrange the current form (see
  [Customizing forms](customizing-forms.md)).
- **Overrides** — property overrides on standard fields and orphaned
  customizations (see [Customizing forms](customizing-forms.md)).

## Adding a field

Fill in the form:

- **Label** — the display name, up to 120 characters (for example
  `Loyalty tier`). The internal **name** is derived from it automatically
  (lowercase letters, digits, underscores) and stays editable until you
  change it by hand. The name can never be changed after creation.
- **Type** — one of `data` (short text), `text` (long text), `int`
  (whole number), `decimal`, `check` (yes/no), `date`, or `select` (a
  fixed list of options). The type can never be changed after creation.
- **Options** — for `select` only: one option per line, unique, at most 50.
- **Required** — when on, every record must have a value.
- **Show in list** — when on (the default), the field becomes a list
  column.
- **Help text** — up to 500 characters, shown under the field on the form.

Choose save to create it. The list, form, and filters pick it up
immediately — no reload needed.

## Editing and deactivating

From the **Fields** tab you can edit a field's label, options, required
flag, list visibility, and help text. Deactivating removes the row: the
field disappears from forms, lists, and filters, but stored values are
kept — recreating a field with the same name brings the old values back.

## Limits

- A field name must start with a letter, use only lowercase letters,
  digits, and underscores, and must not clash with a standard field or a
  reserved name.
- Values are validated on save (type, required, select membership);
  unknown values are rejected with a field error.
- Reads need the record type's read grant; creating, editing, and
  deactivating need the Tenant Admin role — anything else gets a 403.
