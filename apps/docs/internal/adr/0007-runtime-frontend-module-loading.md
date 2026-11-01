# ADR-0007: Runtime frontend module loading

- Date: 2026-11-01
- Status: accepted
- Deciders: framework team
- Supersedes: [0002](0002-build-time-frontend-loading.md) (partially: the rejection of runtime loading)
- Superseded by: none

## Context

[ADR-0002](0002-build-time-frontend-loading.md) chose build-time
registration for module UI: adding a module with UI needs a web-app
rebuild. That was the right cost trade before any business module
shipped. Since then [ARCHITECTURE.md §9.15](/root/ARCHITECTURE#915-delivery-models-self-hosted-and-the-hosted-service)
made runtime module installation without rebuilding the platform image
a requirement: the hosted service is the same images plus operations
configuration, and operators add or upgrade modules while replicas run.
A new backend without its UI (or a rebuild per module change) breaks
that model, so the frontend needs the runtime half of §17.5.

## Decision

Load module bundles as ES modules via dynamic `import()` from a
manifest, with the shared dependencies (React, engine, UI, Lucide,
TanStack, router) served as versioned ES modules under `/shared/` and
mapped through an inline import map installed before any module
script. The Platform API install/upgrade job (and
`erp modules publish-frontend`) validates each bundle (manifest,
platform range, SHA-384 of every file, optional Ed25519 signature),
stores it under a configured directory and records it in
`meta.frontend_bundle`; the API serves installed bundles read-only at
`/api/v1/frontend-modules/{module}/{version}/{path}` with immutable
long-cache headers and lists each tenant's enabled bundles (entry URL,
hash, version) at `GET /api/v1/meta/frontend-modules`.

The loader verifies shared-dependency ranges, the SRI hash before
executing, and the signature when the deployment requires it, then
registers through the same `defineFrontendModule` registry; a runtime
bundle wins over the build-time module only when strictly newer, and
every failing bundle disables itself with a visible, logged reason.
Trust follows §9.15: self-hosted trusts installed bundles (signatures
optional), the hosted service requires signatures, and third-party
frontend code never loads into the shared origin there (remote modules
/ sandboxed iframes instead).

The build-time path stays the default for self-hosted images; the
`standard` quick-start never exercises the runtime loader.

## Alternatives considered

- **Module Federation (webpack/vite plugin):** still rejected — a
  bespoke manifest plus import map covers the versioned-singleton
  need with no extra framework, license, or CDN surface.
- **Iframe embedding per module:** still rejected for first-party UI
  (breaks theming, navigation, permission context); kept as the path
  for untrusted third-party code, not implemented here.
- **Bundling shared dependencies into each module:** rejected — two
  React copies break hooks across the boundary; singletons are the
  correctness requirement, not an optimization.

## Consequences

- Adding a module no longer implies a web rebuild on the hosted
  service; self-hosted keeps the rebuild (plus an optional publish).
- The web build externalizes the shared specifiers to `/shared/` URLs
  (verified singletons in production); `dev` keeps pre-bundling with a
  documented second-copy caveat for hook-using runtime modules.
- New failure modes (hash mismatch, range refusal, unsigned bundle on
  a signing-required deployment) all degrade to a logged, visible
  per-module refusal — never a broken shell.
- Bundle compatibility is a build-time concern for module authors
  (same shared majors) plus a runtime check, not a lockfile.

## Open questions

None; the §27 marketplace items (module review process) decide how
third-party bundles earn trust, not the mechanism.
