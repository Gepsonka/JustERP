---
title: "Child tables"
---

# Child tables

A `table` field shows the rows of a child entity. From 768 px on, people edit
them in a grid; below that, rows are cards ([Lists and forms on
phones](./phones.md)). Both work for every child entity without code.

## Choose the columns

By default the grid has a column for every field of the child entity, in the
order you declared them. With more than about seven, choose the ones people
fill in for every row. The rest stays reachable: **Open row** shows all
fields of the row.

Mark them on the child entity, and every form uses your choice:

```yaml
fields:
  - name: account
    type: link
    target: accounting.Account
    options: { in_grid: true, width: 220 }
  - name: debit
    type: currency
    options: { in_grid: true }
  - name: remarks # only in the opened row
    type: data
```

Or choose per form, with `column` elements below the table field. This wins
over `in_grid`, and it can also change the order and the label:

```yaml
- field: { id: f_lines, field: lines }
  children:
    - column: { id: c_line_item, field: item, width: 220 }
    - column: { id: c_line_qty, field: qty }
    - column: { id: c_line_rate, field: rate, label: Unit price }
```

**Widths** are pixels at the browser's normal text size, and are a minimum.
You rarely need one: numbers, amounts and dates are always wide enough for their
value, and the other columns share the space that is left.

A `read_only` column shows its value as text on a shaded cell, and Tab skips
it.

Amounts of money should have the type `currency`, not `decimal`. Only
`currency` fields of the parent appear in the totals below the rows.

## What the grid does for you

- Linked records show their title and are searched by it. Titles are looked
  up in batches with the user's own rights. A record the user may not read
  shows a neutral text, never its id.
- The keyboard works as described in [Working with
  documents](../working-with-documents.md#rows).
- A server error for `lines[1].qty` appears at that cell. Report errors in
  child rows with this path, the first row being `lines[0]`.

A widget you registered for `ChildEntity.field` is used in the opened row,
not in the grid.
