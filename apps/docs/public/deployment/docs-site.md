---
title: Docs site hosting and releases
---

This page is for maintainers: where the public docs site is hosted,
how it deploys from CI, and how the docs are versioned per release.

## Hosting

The site (`apps/docs`, Docusaurus 3) is hosted on **GitHub Pages**
as a project site, served from the `github-pages` environment:

- The Docusaurus `url` and `baseUrl` come from the `DOCS_URL` and
  `DOCS_BASE_URL` environment variables, so the same config serves
  local preview (`pnpm --filter @justerp/docs start`) and Pages.
- The deploy workflow computes both from the repository
  (`https://<owner>.github.io/<repo>/` with base `/<repo>/`).
  A custom domain keeps working: point the domain at Pages and set
  `DOCS_BASE_URL` to `/` for that deployment.

One-time setup (repository admin): Settings / Pages / Build and
deployment / Source: **GitHub Actions**. No `gh-pages` branch is used.

## Deploy from CI

`.github/workflows/docs-deploy.yml` runs on every push to `master`
that touches the site or the root files it renders
(`ARCHITECTURE.md`, `README.md`, `skills/*.md`), and on demand via
`workflow_dispatch`:

1. Install with `pnpm install --frozen-lockfile`.
2. `pnpm --filter @justerp/docs build` — broken links, broken
   anchors, and broken Markdown links fail the build (`throw`),
   so a deploy never ships a broken site.
3. Upload `apps/docs/build` and deploy it with the official
   Pages actions.

Pull requests do not deploy; they build the site through the `docs`
scope of PR CI (`tests.yml`), which runs the same build command.

## Per-release versioning

The public docs are versioned per release with Docusaurus versioning
(`skills/DOCS.md`, rule 5). No release has been cut yet, so there is
no `versions.json` — the first release creates it:

```bash
# At release time, from the repository root:
pnpm --filter @justerp/docs exec docusaurus docs:version:public <tag>
```

This snapshots the current `public/` pages under
`public_versioned_docs/version-<tag>/`, the sidebar under
`public_versioned_sidebars/version-<tag>-sidebars.json`, and records the
version in `public_versions.json`; commit all of it in the release.
(Dry-run proven with a throwaway `99.0-dryrun` version: only those three
new paths appear, no tracked file is modified.) Afterwards the site
serves the newest released version at `/` and the in-development docs
under `/next/`, with a version dropdown in the navbar.

Rules for later releases:

- Cut one docs version per product release, using the release tag.
- Never edit a snapshot under `public_versioned_docs/`; fix the
  current docs instead, and let the next release carry the fix.
- The docs build stays a CI gate: versioned pages must also pass
  the broken-link checks.
