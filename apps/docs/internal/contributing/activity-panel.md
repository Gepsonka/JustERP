---
title: Activity panel
sidebar_position: 6
---

The form view's Activity rail (`apps/web/src/views/ActivityPanel.tsx`)
shows a document's history and its comment thread side by side, from the
timeline (#28) and comments (#35) endpoints — no per-entity code. The
panel renders inside `FormView.tsx`'s `Activity` card (aside on wide
screens, a section below the form on narrow ones), hidden for new
documents, with the collapsed state persisted per user in `localStorage`
(always behind `try/catch`, so the page works without storage).

## Data flow

- `packages/engine-web/src/api-client.ts` — `getTimeline` (keyset over
  `next_cursor`, `limit` 50), `listComments`, `createComment`,
  `patchComment`, `deleteComment`, `listMentionable` (`q`, `limit`); the
  React Query keys live in `query-keys.ts` (`activityKeys`).
- `apps/web/src/engine/activity.ts` — `useTimeline` (`useInfiniteQuery`,
  `fetchNextPage` behind "Load older"), `useMentionable` (blank query
  lists everybody), `useCreateComment` (optimistic insert with a pending
  row, rollback plus toast on error), `usePatchComment`,
  `useDeleteComment` (marks the cached item as a tombstone).
- `actorDisplayName` / `authorDisplayName` resolve actor ids to the
  mentionable list; unknown actors render as `Someone`, never a raw UUID.
  Timestamp formatting (`formatRelativeTime`, `formatAbsoluteTime`) and
  mention helpers (`renderCommentSegments`, `mentionQueryBeforeCursor`,
  `applyMentionPick`, `pruneMentions`) are pure and unit-tested.

## Rendering

- Kinds map to small `Icon` dots on a vertical line: `created`,
  `updated` (changed fields label plus old → new value; status-like
  fields render as old `StatusBadge` → new `StatusBadge`), `submitted`,
  `cancelled`, `amended`, `deleted`, `system` (admins only — the API
  already hides these), `comment` (author, relative time with the
  absolute time in the `title` tooltip, body in a muted rounded block,
  `@Name` in the primary colour), and deleted comments as a muted
  tombstone ("This comment was deleted.").
- The composer is a textarea (`Write a comment… type @ to mention`) with
  a `Comment` button (disabled while empty or sending), API field errors
  under the control, and an @mention picker: typing `@` opens a Popover +
  Command list of `listMentionable` results, selecting inserts `@Name`
  and records the id (removed names are pruned before submit). Edit and
  delete go through a menu on the comment; Tenant Admins may delete any;
  delete needs an `AlertDialog` confirm.
- Loading shows a skeleton, errors a retry, emptiness
  ("No activity yet."). Touch targets are at least 44 px; at 375 px the
  panel becomes a section below the form; both themes come from
  design tokens.

## Testing

- Unit: `apps/web/src/views/ActivityPanel.test.tsx` (every item kind,
  composer empty/sending/error, mention picker pointer and keyboard,
  edit, delete incl. admin, pagination, collapse persistence with
  failing `localStorage`, tombstone) with MSW route overrides.
- E2E: `apps/web/e2e/activity-panel.spec.ts` (mocked API routes, stubbed
  realtime socket like `icon-shell.spec.ts`; text assertions that could
  be substrings use `{ exact: true }`) at 1280 px and 375 px, light and
  dark: add a comment with a mention, see it in the feed, edit it,
  delete it.
