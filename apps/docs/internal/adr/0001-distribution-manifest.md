# ADR 0001: Distribution manifest and `erp build`

Date: 2026-10-30 · Status: accepted · Issue: #85

## Context

`ARCHITECTURE.md` §9.8 defines a distribution manifest (`justerp.deploy.yaml`)
and an `erp build` pipeline that turns first-party, custom, and third-party
modules into reproducible container images plus compose and Helm values. §9.9
describes modules as independent repositories with a module index, `erp dist
init/add/upgrade`, and `erp up`. The issue scope is the `erp build` +
`justerp.deploy.yaml` half of that vision; this ADR records what was built,
why, and what stays for later tickets.

## Decision

- Manifest format follows §9.8 exactly: `apiVersion: justerp/v1`,
  `kind: Distribution`, `name`, `version`, `platform` range, `modules` with
  `source: builtin | {path} | {git, ref} | {package, index}`, plus
  `remote_modules`, `defaults.enabled_for_new_tenants`, and `image`
  (`registry`, `name`, `platforms`). Validated by
  `schemas/justerp.deploy.schema.json` plus structural checks in
  `tools/erp-cli/src/erp_cli/build.py` (mirroring how `module.yaml` keeps
  schema validation and structural conversion as two layers).
- `platform` is also accepted as an optional range in `module.yaml`
  (`schemas/module.schema.json`); absent means compatible with any platform.
  The platform version is the installed `erp-core` version. Both the
  distribution range and every module range must admit it, or the build fails.
- Dependency resolution reuses `erp_core.modules.resolver.resolve`, so
  missing dependencies, version conflicts, and cycles fail with the same
  messages as startup resolution, prefixed with `distribution build failed:`.
- Patch checking in `erp build` is static, not a database compile: every
  entity YAML must parse with `entity`/`module` keys, every view YAML must
  parse with a `view` key, and every patch `target` must resolve to an
  entity (`crm.Customer`) or view (`crm.Customer.form`) defined by a module
  in the distribution. The full `metadata compile --check` still runs where
  a database exists (the generated `migrate` job and CI).
- Reproducibility: `erp build` writes `justerp.lock` (JSON, sorted keys)
  pinning each module's version, git commit or package hash, plus a
  `manifest_sha256`. With an up-to-date lockfile the build is fully offline
  and byte-identical: module order is topological then alphabetical, and all
  generators emit LF with a trailing newline and no timestamps. `--frozen`
  fails instead of fetching when the manifest drifted or the lock is stale.
- One runtime image serves `api`, `worker`, and `migrate`, selected by the
  `$ERP_ROLE` environment variable in the generated entrypoint. The web
  image builds the React app with a generated `modules/index.ts` (§17.5,
  Phase 1: build-time module list). Image build details, verified by
  building the example distribution in this ticket:
  - Backend images install the workspace with `uv sync --locked --no-dev
--no-editable` into `/app/.venv` (`UV_PROJECT_ENVIRONMENT`, so console
    script shebangs match the runtime path), with `uv` itself pinned via a
    `ghcr.io/astral-sh/uv` builder stage (`UV_VERSION`). `uv` floats broke
    a build here (stale `0.9.30` could not read the lockfile), hence the pin.
  - Web images wire non-builtin module frontends with `pnpm add
<spec> --lockfile-only` (path/git modules resolve `<pkg>@workspace:*`
    from the staged sources; package modules use the locked version), then
    install with `--frozen-lockfile` and build. A module that declares
    `frontend_package` but ships no `frontend/` directory fails the build
    instead of producing a dangling import in the generated index.
- Environment variables match the settings classes exactly: the api reads
  `ENGINE_DATABASE_URL` plus the `JWT_*` JWKS settings, the worker reads
  `WORKER_*` plus the engine DB its job handlers use, and `migrate` takes
  the admin `DATABASE_URL`. `JWT_ISS` must equal the `iss` claim the token
  issuer mints (since #327 the auth sidecar, for example
  `http://127.0.0.1:5173/auth`, set the same on `auth` and `api`); only `JWT_JWKS_URL` uses
  the container-reachable `host.docker.internal` host. A test fails the
  build if a generated variable is unknown to `.env.example`/settings.
  _Superseded in part by issue #362 (2026-12-18): there is one application
  role, so the api, the worker and `migrate` all read `DATABASE_URL`;
  `ENGINE_DATABASE_URL` and `WORKER_DATABASE_URL` no longer exist._
- Default output directory is `<manifest-dir>/build`; generated Dockerfiles
  assume the repository root as build context, and the generated compose
  carries matching `build:` sections (context + dockerfile relative to the
  compose file) so `docker compose up --build` works out of the box.
- Secrets never appear in the manifest, lockfile, Dockerfiles, compose
  file, or Helm values; they come from the environment or a secrets manager.

## Consequences

- New in-process code reaches production only through a manifest change and
  a new image, keeping the §23 "no third-party code in-process at runtime"
  rule reviewable: `erp build` prints each module's source before fetching.
- Module backend packaging convention for non-builtin sources: a `backend/`
  directory holding a Python project that pip-installs and registers an
  `erp.modules` entry point (the §9.9 repository layout).

## Left to later tickets (not in #85)

- Module index, `erp dist init/add/upgrade`, and `erp up` (§9.9).
- The `deploy/helm/justerp` chart itself; `erp build` only generates values.
- Publishing platform artifacts (wheels, npm packages, base images, §9.9).
- The module development environment (`erp dev` from a module repo, §9.10).
- Remote-module deploy-time registration beyond recording `remote_modules`
  in Helm values.
