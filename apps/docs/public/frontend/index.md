---
title: "Frontend modules"
sidebar_position: 6
---

# Frontend modules

The `@justerp/engine` API for module UI: `defineFrontendModule`, the
registry, slots, and the build wiring. Metadata views already render
standard CRUD from YAML — write a frontend module only for custom
widgets, injected panels, extra pages, or buttons on documents and lists.

Covered by `packages/engine-web/tests/registry.test.tsx` (registration,
duplicates, unknown slots and keys), `apps/web/src/modules/places.test.ts`
(the app renders every slot, and what modules register for a record type or
field names one that exists) and `apps/web/src/modules/index.test.ts`
(generated index freshness).

## `defineFrontendModule`

`packages/engine-web/src/define-module.ts`. The function is a typed
pass-through — it validates nothing itself; the `FrontendRegistry`
validates on registration. A module definition:

```ts
import { defineFrontendModule } from "@justerp/engine";

export default defineFrontendModule({
  name: "quality",
  // Custom editor for one field (the key is always module.Entity.field):
  widgets: {
    "quality.QualityCheck.result": ({ value, onChange, readOnly, disabled, error }) => null,
  },
  // Components injected into named regions of any module's views:
  slots: {
    "quality.QualityCheck.form.footer": () => null,
  },
  // Extra pages:
  routes: [
    { path: "/quality/board", component: () => null, permission: "quality.QualityCheck.read" },
  ],
  // Navigation entries (merged with the manifest navigation):
  navigation: [{ section: "Operations", label: "Quality board", path: "/quality/board" }],
});
```

Field reference: `WidgetProps` is `{ def, value, onChange, readOnly?,
disabled?, error?, formValues?, setFormValue?, locale? }`; `SlotProps` is `{ doc?, meta?, ... }`. A definition
holds these five keys and no other: the registry refuses the rest, because
the app would show nothing for it. Buttons on documents and lists are slot
components, see [Slot names](#slot-names). Navigation icons are Lucide
component names rendered with `aria-hidden`; an icon-only button needs an
accessible label.

`setFormValue(field, value)` writes another field of the form, for a value that
brings others along: picking a customer on an invoice fills in the address. Only
a form passes it, not a table row. Write the other fields in the same moment as
your own, or a quick save sends half of each. If their values are still to come,
empty the fields with `setFormValue(field, null, { unknown: true })`: a save before then
leaves them out, so the server decides. When the person empties a field that you
filled in, the form sends `null`, also on a new document.

A widget calls `onChange(null)` when the person empties the field; the form then
sends `null`. Offer a way to do that, by mouse and by keyboard, unless
`needsValue(def)` (from `@justerp/engine`) is true: the server then refuses an
empty field. `def.required` alone is not enough, because a field with a default
may be left out of a new document and still not be emptied.

`readOnly` and `disabled` are two things. With `readOnly` the person may read the
value but not change it: keep it reachable with `Tab`, and let its text be
selected and copied (`readonly` on an input, not `disabled`). `disabled` is for
the moment a save takes.

## Unsaved input

A page of your own that people edit on tells the app when it holds input
the server does not have. The app then asks before it is lost: on links,
the Back button, signing out, switching the company, and closing the tab.
The forms the app draws from your metadata do this already.

```tsx
import { forgetUnsavedChanges, useUnsavedChanges } from "@justerp/engine";

export function BoardEditor(): JSX.Element {
  const navigate = useNavigate();
  const [draft, setDraft] = useState(saved);
  useUnsavedChanges(draft !== saved);

  async function saveAndLeave(): Promise<void> {
    await save(draft);
    // Saved just now: this navigation has nothing to ask about.
    forgetUnsavedChanges();
    await navigate("/quality/board");
  }
  // ...
}
```

Add no `beforeunload` listener of your own.

## Link fields in a dialog of your own

A link field shows what was typed last, and its value follows when the search
answers. A button that sends the value at once can therefore send another
record than the one on the screen. Give the button to `useAfterLinks`:

```tsx
const [account, setAccount] = useState<string | null>(null);
const { links, run, waiting } = useAfterLinks(() => void send(account));

<PendingLinksScope links={links}>
  <LinkWidget value={account} onChange={/* … */} disabled={waiting} /* … */ />
</PendingLinksScope>
<Button disabled={waiting} onClick={run}>Record payment</Button>
```

`run` waits for searches that are still running and then calls the function of
the latest render, so it reads the new value. It does nothing when a name has
no clear match, because the field says so, or when the dialog was closed. If a
confirmation follows, open it in that function. Use `LinkWidget` outside the
generic form only like this.

## Slot names

Slots address another module's views without touching its code. The
standard regions (`packages/engine-web/src/registry.ts`,
`STANDARD_SLOT_NAMES`):

| Slot                        | Where                                                                     | Props                                                                              |
| --------------------------- | ------------------------------------------------------------------------- | ---------------------------------------------------------------------------------- |
| `{entity}.form.actions`     | Beside Save on a saved document                                           | `RecordActionSlotProps`                                                            |
| `{entity}.form.notices`     | Above the fields of a saved document                                      | `entity`, `documentId`, `doc`, `docstatus`                                         |
| `{entity}.form.footer`      | Below the form of a saved document                                        | `entity`, `documentId`                                                             |
| `{entity}.list.toolbar`     | Beside New above a list                                                   | `entity`, `entityLabel`, `columns`, `filters`, `orderBy`, `canCreate`, `canExport` |
| `{entity}.list.row_actions` | In the bar with the number of selected rows, only while rows are selected | `RowActionSlotProps`                                                               |
| `app.dashboard.widgets`     | Cards on the start page, below the charts                                 | none                                                                               |
| `app.header.actions`        | The header, for example the notifications bell                            | none                                                                               |
| `app.mobile.tabs`           | The bar at the bottom of a narrow screen                                  | none                                                                               |

An empty slot renders nothing. Any other name is refused when the module
registers.

A contribution keyed by the `{entity}.*` template (for example
`{entity}.list.toolbar`) serves every entity's matching region without
enumerating entities the module must not know — the import/export list
buttons work this way. Exact entity keys still win and render first.

## Cards on the start page (`app.dashboard.widgets`)

Render one `Card` that fits half the page, or `null` when it has nothing to
offer this person: everybody has the start page. `useMayRead("reporting.Report")`
says whether the person may read a record type, for a link to its page;
`useMayCreate` is the same for a button that creates one.

## Actions for the selected rows (`{entity}.list.row_actions`)

`RowActionSlotProps` names the `entity` and the selected `documentIds`, in the
order of the list. The bar is dark in the light theme: use
`<Button variant="secondary" size="sm">`. The selection is only what is on the
current page of the list. Module printing uses this slot for printing many
documents at once.

## Notices above a form (`{entity}.form.notices`)

For what a record still lacks. Render `<Hints title hints />` from `@justerp/ui`,
which shows nothing without a hint. Put the version of `doc` in the query key, so
that a save asks again.

## Record actions (`{entity}.form.actions`)

The generic form renders this slot in its header actions row (next to
Save and the lifecycle buttons) for every saved document. Contribute
a button that runs one of the module's flow actions — for example
sales `"Create Sales Order"` on an accepted quotation — without the
kernel naming the module. The slot receives `RecordActionSlotProps`
(`entity`, `documentId`, the saved `doc`, `docstatus` (0 Draft /
1 Submitted / 2 Cancelled, `null` for non-submittable entities),
`workflowState`, `canWrite`, and a `reload` helper that refetches the
source document). `canWrite` is the answer the form itself goes by: whether
the user may change this very record, by roles, shares and record rules. It is
`false` until the server has answered.
Return `null` unless the action applies (wrong entity, unusable
state, no write grant); the outlet renders nothing while no enabled
module contributes, and makes no request itself. Run the module route
with `callModuleRoute(path, init)` (or the stable `useModuleRoute()`
callback, see [Calling your API](#calling-your-api)), and leave
display, `reload`, and navigation to the new draft to the component.
Narrow the document with `recordDocField(doc, field)` /
`recordDocLines(doc, field)`.

Use `useSlotComponents(slot, props)` to render a region and `useWidget(entity,
field)` to resolve an override. Read regions with `<Slot name={...} />`
in custom pages so other modules can inject into yours.

## Calling your API

Call your module's routes through `@justerp/engine`, never with a bare
`fetch`: the API refuses a request without the session's token, and lint
rejects `fetch` in `modules/<name>/frontend/src`. The helpers send
through the app's own API client, so an expired token is renewed,
signing out and switching tenants behave as on the app's pages, and the
server answers in the user's language.

| Helper                           | Use it for                                                                                                            |
| -------------------------------- | --------------------------------------------------------------------------------------------------------------------- |
| `callModuleRoute<T>(path, init)` | A JSON route. Returns the body; a refusal throws `ApiError` with the `status`, `fieldErrors` and the server's detail. |
| `fetchModuleRoute(path, init)`   | A successful `Response`, for downloads and other bodies; a refusal throws the same `ApiError`.                        |
| `readModuleFile(response)`       | The `blob`, `filename` and `contentType` of a download.                                                               |
| `sendModuleRequest(path, init)`  | The `Response` whatever its status, when the module maps refusals itself.                                             |

```ts
import { callModuleRoute, fetchModuleRoute, readModuleFile } from "@justerp/engine";

await callModuleRoute("/api/v1/m/quality/checks", {
  method: "POST",
  body: JSON.stringify({ item }),
});
const file = await readModuleFile(await fetchModuleRoute("/api/v1/m/quality/report"));
```

Any other error than an `ApiError` means that nobody knows what became of the
request: there was no answer, or it broke off. For a write that must not happen
twice use `postOnce` (see [the SDK](../authoring/sdk.md)), and `RepeatSafeUpdate`
for changes of a record, which `updateDocument` sends with a key.

If the record was anonymized before a lost answer was asked for, the API no
longer keeps that answer. `RepeatSafeUpdate.wasErased` is true then: what your
page still shows may be what was erased, and the record can look as it did
before the change, so its version does not tell. Send nothing more of it until
you have loaded the record again, and then call `forget()`.

A string `body` is sent as `application/json` unless you set another
type; `FormData` keeps the browser's multipart header. `path` must be on
the app's own origin (it starts with `/`), so the token cannot reach
another host. A presigned storage link carries its own signature: open
it as a link, do not request it through these helpers.

A page that keeps what it loaded in local state has to start over on a
tenant switch, for example by keying its component on
`useSessionStore((state) => state.tenantId)`.

In tests, set a token with `useSessionStore.getState().setSession(...)`
and stub the global `fetch` to refuse requests without it, so the test
goes through the real helper.

## Registry and enablement

`FrontendRegistry` owns every installed frontend module: names must be
unique and match `module.yaml`, widget keys must be `Entity.field`,
slots must use known regions, routes need a leading `/`. Violations
throw at startup — misconfigurations fail the build, not the click.
`setEnabledModules` filters the registry per tenant, so disabled
modules contribute no routes, slots or navigation. The shell takes the
enabled list from the navigation endpoint: every module the tenant has
enabled and the user's module profile does not block, with or without
menu entries. So a module that only adds buttons to other modules' pages
is mounted too. The kernel's own widgets are always on.

Being mounted says nothing about what the user may do. A button your
module puts on another module's page has to check the right it needs: the
`canWrite` or `canCreate` prop of the slot for the entity on screen, and
`useMayCreate("<module>.<Entity>")` from `@justerp/engine` for an entity
of your own that the button creates.

## Build wiring

The web app does not import frontend modules by hand.
`apps/web/scripts/generate-modules.ts` scans
`modules/*/frontend/package.json`, orders modules by each manifest's
`depends`, and writes `apps/web/src/modules/index.ts`. After adding,
removing or renaming a frontend package:

```bash
pnpm --filter @justerp/web build:modules
pnpm --filter @justerp/web build:modules --check
```

The `--check` variant is a CI gate (`index.test.ts` fails when the
committed file is stale) — always commit the regenerated index. The
package itself needs `main`/`types`/`exports` pointing at the module
entry (`./src/index.ts`) and a `private: true` marker; see
`modules/core/frontend/package.json`. Theming comes from chart tokens
(`--chart-1` … `--chart-6`) and UI primitives from `@justerp/ui` —
never hard-code colors, radii or raw SVGs in module UI.

## Runtime loading (Phase 2)

Build-time bundling stays the default for self-hosted images: the app
ships with its modules baked in and needs a rebuild per module change.
The hosted service instead installs modules at runtime without
rebuilding the platform image — the web shell then loads each
module's frontend bundle with dynamic `import()`.

### Bundle format

A module author builds a self-contained ES module (single file) with
the shared dependencies external:

```bash
pnpm --filter @justerp/module-crm build:bundle
pnpm --filter @justerp/module-crm build:bundle -- --platform ">=0.1,<2"
pnpm --filter @justerp/module-crm build:bundle -- --sign-key key.pem --key-id 2026-11
```

The build writes `frontend/dist/index.js` (plus any imported CSS) and a
`bundle.json` manifest: module name, version, entry, per-file paths
with SHA-384 hashes and sizes, module `depends`, the platform version
range, the shared-dependency versions it was built against, `routes`,
and the optional signature (Ed25519 over the raw entry bytes) and
navigation entries.

`routes` is the path of every route the module registers. The build reads
them by running your module in Node, so do not write them by hand, and
keep browser objects (`window`, `document`) out of the code that runs on
import: the build stops if the module cannot be imported without them.

The manifest is validated on publish — bad manifests, hash
mismatches, platform-range violations, path escapes (`..`, absolute
paths) and oversize bundles are refused before anything is stored.
Declare the platform range and navigation in
`frontend/bundle.meta.json` next to the package:

```json
{
  "platform": ">=0.1",
  "navigation": [{ "section": "Sales", "label": "Loyalty", "path": "/loyalty", "icon": "Gift" }]
}
```

### Import maps and shared dependencies

The shell serves every shared dependency as a versioned ES module
under `/shared/` (`react`, `react-dom`, `react-dom/client`,
`react/jsx-runtime`, `@justerp/engine`, `@justerp/ui`,
`lucide-react`, `react-router-dom`, `react-router`,
`@tanstack/*`) and installs an inline import map in `index.html`
before any module script, mapping the bare specifiers to those URLs.
`pnpm --filter @justerp/web build:shared -- --write` rebuilds the files
and regenerates the committed `index.html` import map plus
`src/shared/versions.ts` (the `dev` and `build` scripts run the same
script without `--write`, so they never rewrite the tracked files and
fail with the regenerate hint when the map is stale); `index.html` and
`src/shared/versions.ts` are committed and freshness-checked, the
built files are not. `react-router` is the transitive companion of the
app's `react-router-dom@7` (same lockstep version), resolved from its
parent's directory — never the docs' `react-router@5` hoist. Production builds externalize the same
specifiers, so shell and runtime modules share one copy of React —
hooks keep working across the boundary. In `dev` the app keeps Vite's
normal pre-bundling, so runtime modules there run against a second
copy: hook-using modules must be verified in a production build
(`vite build && vite preview`).

Module UI must only import the shared bare specifiers plus code it
bundles itself. In particular: use the shared `@tanstack/react-router`
and `react-router-dom` copies for routing (never bundle your own),
resolve icons through the `icon:` names (Lucide, rendered by the
shell), and keep route components free of assumptions about the
shell's router state.

### Loader, isolation, trust

After sign-in the shell fetches the tenant's enabled bundles from
`GET /api/v1/meta/frontend-modules` and, per bundle in dependency
order: leaves out a bundle with a dependency that is not installed (an
installed one counts, with a frontend of its own or without), refuses
shared-dependency majors it was not built against,
fetches the entry and verifies its SHA-384 before executing, verifies
the Ed25519 signature when the deployment requires it, imports the
module and registers it through the same `defineFrontendModule`
registry as the bundled modules. A bundle present in both loads once —
the runtime bundle wins only when strictly newer. Every bundle is
isolated: a failing bundle records a visible, logged reason (toast
plus error report) and disables itself without breaking the shell,
and every loaded route and slot renders inside an error boundary that
unregisters the module on a render throw.

### Pages before and without the code

A runtime module's routes exist only once its bundle is in, so the shell
does not call a path unknown before that:

- A reload, a bookmark or a link to such a page shows **Loading page…**
  until the tenant's bundles are loaded. **Page not found.** comes only
  after that.
- No module page shows before the menu has answered, built-in modules
  included: the menu says which modules this person may use.
- A module that could not be loaded (or that crashed) says so on its
  pages, and names the modules that have to be installed first where that
  is the reason. For a bundle that never ran, the shell knows the pages
  from `routes` in `bundle.json`, and from its `navigation` entries: each
  path and everything below it. A bundle built without `routes` has only
  the latter, so build it again.
- If the list of bundles cannot be fetched or read, an unknown path says
  that the page could not be loaded, the browser console has the error,
  and administrators see a message in the Apps page.
- Enabling, installing or upgrading a module in the Apps page fetches the
  list again, so its pages work at once for the person who did it. Modules
  already loaded are left as they are; other users get the change when
  they next load the app.

Trust follows the delivery model: self-hosted installs trust installed
bundles (signature checking optional), while the hosted service sets
`JUSTERP_FRONTEND_SIGNING_REQUIRED=1` so the loader refuses unsigned
bundles. Third-party frontend code is never loaded into the shared
origin on the hosted service — customer code runs as remote modules
or in sandboxed iframes instead (see
[Remote modules](../remote-modules/index.md)); in-process runtime
bundles are first-party or vetted code only.

### Publishing

```bash
erp modules publish-frontend crm            # validate + publish to the running platform
erp modules publish-frontend crm --sign-key-file key.pem --key-id 2026-11
```

The Platform API install/upgrade job publishes `frontend/dist`
automatically when the module ships it; uninstall removes the files
and the record. The API and the CLI must point at the same bundle
store (`$JUSTERP_FRONTEND_BUNDLES_DIR`, a shared volume in
production). See [Self-hosting](../deployment/self-hosting.md) for
the operator side.
