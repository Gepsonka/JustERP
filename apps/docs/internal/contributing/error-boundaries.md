---
title: Error boundaries
sidebar_position: 7
---

One failing panel must never unmount the page. Every self-contained
section renders inside its own `ErrorBoundary`, so a render throw
degrades to a themed fallback card with Retry while the rest of the
page keeps working (issue 183).

## The boundary

`packages/ui/src/components/error-boundary.tsx` owns the class
component (`getDerivedStateFromError`, `componentDidCatch`) and the
themed default fallback:

- Props: `children`, `fallback` (a render prop receiving `{ error,
reset }`), `resetKeys` (changing any entry clears the error and
  re-renders the children), `onError`, and an optional `name` used for
  logging only.
- The default fallback is a `Card` with `role="alert"`, the text
  "Something went wrong in this section", and a Retry button that
  resets the boundary. A chunk-load failure (a rejected dynamic
  import) instead reads "Could not load this part of the app."
- Technical details (the error message and the React component stack)
  render collapsed inside `<details>` in development builds only —
  production never shows a raw stack trace.

## Where boundaries sit

| Level            | Location                                 | Notes                                                                                                                                         |
| ---------------- | ---------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------- |
| Whole app        | `apps/web/src/App.tsx`                   | Last resort: `AppErrorFallback` with a Reload button (`window.location.reload()`), logging with `{ boundary: "app" }`.                        |
| Every route      | `apps/web/src/app/RouteBoundary.tsx`     | `RouteBoundary` wraps each route element and resets on pathname change, so navigating away from a crashed route recovers.                     |
| Activity panel   | `apps/web/src/views/FormView.tsx`        | A malformed timeline response blanks the panel, never the form.                                                                               |
| Home chart cards | `apps/web/src/app/HomePage.tsx`          | Each card on its own, so one bad aggregate shape cannot take the grid down.                                                                   |
| Field widgets    | `apps/web/src/views/FormView.tsx`        | Each widget renders inside `field:<name>` with an inline `role="alert"` fallback; the other fields stay editable and the form stays saveable. |
| Link popovers    | `packages/ui/src/widgets/LinkWidget.tsx` | The `LinkCombobox` option list owns a `link-popover` boundary with an inline retry (covers `LinkWidget` and `DynamicLinkWidget`).             |
| Customize dialog | `FormView.tsx`, `ListView.tsx`           | The `CustomizeButton` tree renders inside `customize-dialog`.                                                                                 |

## Logging

`apps/web/src/app/reportError.ts` is the one logging funnel:
`console.error` in development, and a `setErrorReporter` hook point
where the future error-reporting service plugs in. The context is
allow-listed to route, entity and boundary name — request bodies,
tokens and user data are dropped even if a caller passes them, and a
unit test pins that behavior.

## Lazy chunks

Dynamic imports go through `lazyWithRetry`
(`packages/ui/src/components/lazy-with-retry.tsx`): a fresh
`React.lazy` per attempt, so Retry re-imports the chunk instead of
replaying a cached rejection, with the chunk-aware copy above. The
Home page's `lazy.tsx` chart entries all use it.

## Testing a failure

Two dev-only flags force failures in Playwright specs (production
builds ignore them):

- `?throwWidget=<field>` — the named form field widget throws during
  render (`apps/web/e2e/error-boundaries.spec.ts` proves the form
  stays saveable).
- `?throwChunk` — lazy chart imports reject with a chunk-shaped error;
  every loader invocation is counted on
  `window.__JUSTERP_CHUNK_ATTEMPTS__` (dev only) so the spec can prove
  Retry re-imports.

The spec breaks one surface at a time — malformed timeline, throwing
widget, failed chunk — and asserts the rest of the page keeps working
at 1280px and 375px. Unit tests live next to the sources
(`error-boundary.test.tsx`, `lazy-with-retry.test.tsx`,
`reportError.test.ts`).
