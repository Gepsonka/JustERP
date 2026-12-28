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

```python
from erp_core.definitions import Currency, Data, Entity, Link


class JournalEntryLine(Entity):
    table = "accounting.journal_entry_line"
    is_child = True

    account = Link("accounting.Account", in_grid=True, width=220)
    debit = Currency(in_grid=True)
    remarks = Data()  # only in the opened row
```

Or choose per form, with `column` elements below the table field in the view's YAML. This wins
over `in_grid`, and it can also change the order and the label:

```yaml
- field: { id: f_lines, field: lines }
  children:
    - column: { id: c_line_item, field: item, width: 220 }
    - column: { id: c_line_qty, field: qty }
    - column: { id: c_line_rate, field: rate, label: Unit price }
```

Both are checked when the metadata is loaded: `in_grid` must be `True` or
`False`, `width` a number above 0, and a `column` below a table field has to
name a field of the child entity. The last check needs the child entity in
the same module. For one of another module the grid ignores a column it does
not know, and shows all of them if none is left.

**Widths** are pixels at the browser's normal text size, and are a minimum.
You rarely need one: numbers, amounts and dates are always wide enough for their
value, and the other columns share the space that is left.

A `read_only` column shows its value as text on a shaded cell, and Tab skips
it.

Amounts of money should have the type `currency`, not `decimal`. Only
`currency` fields of the parent appear in the totals below the rows. The
grand total (`grand_total`, else the last one) stands out. An amount that
does not apply yet, such as the open amount of a draft, stays out of the
totals when its `depends_on` hides it.

**Unit prices** can have more decimal places than the currency. Mark the field
with `unit_price`, and a price of 0.0035 reads `$0.0035` instead of `$0.00`,
in the grid, the opened row, on phones and in documents that can no longer be
changed. Two decimal places (or what the currency has) always show:

```yaml
- name: rate
  type: currency
  options: { unit_price: true }
```

## What the grid does for you

- Linked records show their title and are searched by it. Titles are looked
  up in batches with the user's own rights. A record the user may not read
  shows "Not available", never its id. If the titles can not be loaded, the
  cell says so and tries again.
- `Tab`, `Enter` and a click elsewhere do not wait for a search. The typed text
  stays in the cell until the answer is there, and then the record is filled
  in, without moving the focus: the one with exactly that name or number, or
  the only match if a word of its name begins like the text. A number is never
  completed: `SKU-1` does not become `SKU-10`. Otherwise the text stays and the
  cell is marked, also when there is no answer after 10 seconds. Saving waits
  for running searches and is refused while a cell is marked. All link fields
  work like this, not only those in rows.
- With the matches on the screen, `Tab` and `Enter` take the highlighted one. A
  click or tap elsewhere never does, because the first match is highlighted by
  itself: only the typed text counts then, by the rule above.
- The keyboard works as described in [Working with
  documents](../working-with-documents.md#rows).
- A server error for `lines[1].qty` appears at that cell. Report errors in
  child rows with this path, the first row being `lines[0]`. If the column
  is not in the grid, the message stands below the row, with a button that
  opens the row.

A widget you registered for `ChildEntity.field` is used in the opened row,
not in the grid. The record found for a typed name goes straight into the cell:
the row may be closed by then, so do not count on the widget's `onChange` there.
