---
title: "Lists and forms on phones"
---

# Lists and forms on phones

Below 768 px the generic views change their layout. Your module gets
this without any code: the views read the same metadata as on a wide
screen. This page says which part of your metadata ends up where, and
what to watch for in your own components.

## Lists become cards

| On the card     | Comes from                                                                                  |
| --------------- | ------------------------------------------------------------------------------------------- |
| Title           | the entity's `title_field`, else the document `name`                                        |
| Badge           | the workflow state, else a select field called `status`, else the first select column       |
| Up to 4 fields  | the other columns of the list view, in the order you declared them; empty ones are left out |
| Search box      | the first filter field (`in_filter`) that is not a select                                   |
| Behind Filters  | the remaining filter fields                                                                 |
| Sorting options | the columns that can be sorted on a wide screen                                             |

So put the most important columns first in the list view. Linked records
show their title, fetched with one request per linked entity.

New records start from the **+** in the title bar; the **New** button is
hidden.

## Forms

Sections have one column. **Save**, the lifecycle buttons and the
workflow transitions move into a bar at the bottom, together with the
grand total. Two or more transitions share one **Workflow** menu there.
The `{Entity}.form.actions` slot stays at the top of the form.

When a save fails, the form moves to the first problem and focuses it. It
finds your widget's field by `aria-invalid="true"`, so set that whenever
you receive an `error`.

## Child tables become cards and a sheet

On wide screens rows are edited in a [grid](./child-tables.md) instead.

A card describes its row with the columns you [chose for the
grid](./child-tables.md#choose-the-columns).

- **Card title:** the first required link column, else the first link,
  else the first text column.
- **Card details:** up to four other columns that have a value, required
  ones first, then amounts.
- **Sheet:** tapping a card opens all columns, each with the widget a form
  would use. A widget you registered for `ChildEntity.field` is used here
  too, although the grid on wide screens does not use it.
- **Problems:** a card shows the messages for its row, and the sheet shows
  them at the field. A server error for `lines[1].qty` lands there too.
- **Live updates:** while a row is open, changes by other users wait.
- **Totals:** the `currency` fields of the parent that its form shows, in
  form order. The bar at the bottom shows `grand_total`, or the last one
  when there is no field of that name.

## Your own components

- Buttons, inputs, selects, checkboxes, tabs, menus and dialogs from
  `@justerp/ui` have touch targets of 44 px on phones. Controls you build
  yourself need `max-md:min-h-[44px]`.
- Prefer CSS (`max-md:` and `md:` classes) to change a layout. When the
  markup has to differ, use the hook. It knows the answer in the first
  render, so the wrong layout never flashes:

  ```tsx
  import { useIsCompact } from "@justerp/ui";

  export function StockOverview() {
    return useIsCompact() ? <StockCards /> : <StockTable />;
  }
  ```

- Call `onChange` while the user types, not only when the field is left.
  The form then knows about the edit, asks before it is lost and does not
  replace it with a live update.
- A wide table belongs in `Table` from `@justerp/ui`, which scrolls
  inside its own box. The page itself must never scroll sideways.
- Something you pin to the bottom of the screen must stay above the tab
  bar: use `bottom-[var(--shell-bottom,0px)]`.
- A message must be on the screen when it appears. Put it next to the button
  that was pressed, and give it `ref={bringIntoView}` from `@justerp/ui` if it
  can be outside the screen all the same.
- In tests, stub `window.matchMedia` so that it matches `COMPACT_QUERY`
  from `@justerp/ui`.

- Show numbers to edit with `decimalEditText(value, language)` and read
  them with `parseDecimalInput(text, language)`, both from
  `@justerp/engine`. The value itself always has a dot.

## What the service worker does

The production build has a service worker, so that the app can be
installed. It stores only the files on the build's own list (`/assets/…`) and one static page for "you are offline". API
answers, sign-in requests, attachments and module bundles loaded at
runtime never pass through it, so you do not need to opt out of anything.
