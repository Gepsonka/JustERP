# ADR-0002: Build-time frontend module loading

- Date: 2026-10-30
- Status: accepted
- Deciders: framework team
- Supersedes: none
- Superseded by: [0007](0007-runtime-frontend-module-loading.md) (partially: the rejection of runtime loading)

## Context

[§17.5](/root/ARCHITECTURE#175-loading-frontend-modules) offers two ways
to load a module's frontend code: build-time registration (the module's UI
package is bundled when the web app builds) or runtime federation. Runtime
federation lets a tenant add UI without redeploying, but costs a versioned
module registry, cross-build compatibility checks, and a new class of
"works in dev, breaks in prod" failures — all before the first business
module ships.

## Decision

Modules ship their UI as part of the web app build (build-time loading).
The `dist-manifest` produced by `erp build` lists the bundled frontend
artifacts, and the server serves exactly that set.

## Alternatives considered

- **Module Federation / runtime remotes:** rejected for now — operational
  cost without a paying use case; the customizer covers tenant-level UI
  changes without code deploys.
- **Iframe embedding of module UIs:** rejected — breaks theming, navigation,
  and permission context.

## Consequences

- Adding or upgrading a module with UI requires a web-app rebuild and
  redeploy; the release pipeline must treat the web bundle as a module
  artifact, not a static asset.
- No runtime version-skew bugs are possible between shell and module UI.
- If independent module repositories (§9.9) ever need deploy independence
  for UI, revisit this ADR — federation becomes the answer and this
  decision's cost analysis flips.

## Open questions

None; the §27 UI-related items (marketplace, dedicated tiers) do not depend
on the loading mechanism.
