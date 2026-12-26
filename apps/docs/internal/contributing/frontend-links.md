---
title: Link widgets and the search endpoint
sidebar_position: 5
---

Link and dynamic-link widgets never list an entity directly. They query the
tenant-, permission- and record-rule-aware search endpoint from #25 and send
back the selected UUID:

```http
GET /api/v1/resource/{entity}/search?q={query}&limit=20
```

The API returns only `id`, `name` and the entity's readable title/search
fields; an empty query returns `{ "items": [] }`, so other tenants' or hidden
records never reach the dropdown. A rejected link comes back as a `400` whose
`errors[]` names the field, and the form renders it under the control.

## Wiring

- `packages/engine-web/src/api-client.ts` — `searchLinks(entity, query,
{ limit, signal })` aborts stale requests; the React Query key lives in
  `query-keys.ts` (`linkKeys.search`).
- `packages/ui/src/widgets/LinkWidget.tsx` — `LinkCombobox` debounces typing
  (~250 ms), shows `name` plus the title field, and resolves a stored UUID to
  its title through the `loadLabel` extra. Resolved titles are cached for
  `LINK_LABEL_TTL_MS` (60 s) so renames surface without a reload, and
  `clearLinkLabelCache()` drops the cache on sign-out, tenant switch and
  after a form save (an unreadable record keeps its raw id and the server
  still validates on save).
- `packages/ui/src/widgets/DynamicLinkWidget.tsx` — the value stays a
  `{ target, id }` object; switching the entity clears the value and the
  sibling entity-key column is written alongside the UUID.
- `packages/ui/src/widgets/pending-links.ts` — names that were typed and still
  wait for their record. `PendingLinks` alone decides who writes the answer and
  when a text is dropped. The field, or the table for all its rows, registers
  as owner while it is mounted and is asked for the value of now; nothing keeps
  a write function from the time of the search. `settled()` tells a waiting
  save whether to go on: not after Discard, Reload or leaving.
- `packages/ui/src/widgets/useAfterLinks.ts` — the same wait for dialogs
  outside the form. "Link fields in a dialog of your own" in the public
  frontend docs shows how to use it.
- `apps/web/src/views/FormView.tsx` — builds the widget `onSearch`/`loadLabel`
  extras from `searchLinks` and maps the API's `400` `errors[]` onto the field.

## Testing

- Unit: `packages/ui/src/widgets/LinkWidgets.test.tsx` (debounce, keyboard,
  empty/error states, label cache, dynamic entity switch) with a mocked empty
  result and a mocked `400`.
- E2E: `apps/web/e2e/link-widget.spec.ts` (mocked routes in
  `apps/web/e2e/link-backend.ts`) at 1280 px and 375 px, light and dark.
