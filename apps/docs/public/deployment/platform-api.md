---
title: Operating through the platform API
sidebar_position: 5
---

Anything an operator can do with the `erp` CLI can be done through the
platform API, and anything a tenant admin can do in the Apps catalog can
be scripted per tenant from here too. The CLI keeps working when the API
is down (same engine, direct database path); the API is for automation —
onboarding scripts, CI jobs, and external tooling. It needs the token of a
platform admin; a [service account](../administration/service-accounts.md)
belongs to one tenant and cannot call it.

All routes live under `/api/v1/platform/...` and need a JWT with the
`platform_admin` claim (a Tenant Admin is not a platform admin: without
the claim every route answers `403`). A platform admin has no tenant data
access — responses carry only platform-level facts (names, states, counts
of tenants per module), never documents, user emails, or per-tenant
configuration. The full route listing is in the
[API reference](../api-reference/index.md).

## Tenants

```bash
BASE=https://erp.example.com

# List tenants (slugs, names, statuses, enabled modules, user counts)
curl -H "Authorization: Bearer $PLATFORM_TOKEN" $BASE/api/v1/platform/tenants

# Create a tenant with a Tenant Admin login. `core` is always enabled;
# `modules` adds more through the same dependency planner as
# `erp tenant create`. The generated password is returned ONCE —
# store it now, it is never stored or shown again.
curl -X POST -H "Authorization: Bearer $PLATFORM_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"slug": "acme", "name": "Acme", "admin_email": "admin@acme.example",
       "modules": ["crm"]}' \
  $BASE/api/v1/platform/tenants

# One tenant, and per-tenant enable/disable with the same
# preview/confirm semantics as the Apps catalog.
curl -H "Authorization: Bearer $PLATFORM_TOKEN" $BASE/api/v1/platform/tenants/acme
curl -X POST -H "Authorization: Bearer $PLATFORM_TOKEN" \
  -H "Content-Type: application/json" -d '{"preview": true}' \
  $BASE/api/v1/platform/tenants/acme/modules/crm/enable
```

Creating an existing slug answers `409`. Enabling preview (`preview: true`)
plans without writing; disabling a module that others need answers `409`
unless `force: true` (data is always kept).

## Modules: install, upgrade, uninstall as jobs

Database-level operations run as background jobs: the `POST` answers `202`
with a job id, and `GET /api/v1/platform/jobs/{id}` reports state
(`queued`, `running`, `succeeded`, `failed`), progress (migration x of y,
metadata sync step), and a safe log. One module operation runs at a time —
a second `POST` while one is queued or running answers `409`.

```bash
# Preview first: dependency-ordered plan with pending migration counts.
curl -X POST -H "Authorization: Bearer $PLATFORM_TOKEN" \
  -H "Content-Type: application/json" -d '{}' \
  "$BASE/api/v1/platform/modules/crm/install?preview=true"

# Install (or upgrade) in the background; poll until it leaves running.
JOB=$(curl -s -X POST -H "Authorization: Bearer $PLATFORM_TOKEN" \
  -H "Content-Type: application/json" -d '{}' \
  $BASE/api/v1/platform/modules/crm/install | python3 -c "import sys,json;print(json.load(sys.stdin)['id'])")
curl -H "Authorization: Bearer $PLATFORM_TOKEN" $BASE/api/v1/platform/jobs/$JOB
```

Re-running an install or upgrade is idempotent: with no new migrations and
no metadata change it succeeds having changed nothing. A job that fails
mid-migration leaves the module in `to_upgrade` with the reason on the job
row — re-run it after fixing the cause.

Uninstalling previews dependents and enabled tenants, needs an explicit
`confirm` naming the module, and never drops data: it disables the module
for every tenant and marks it `to_remove` (hidden from navigation).
Destroying tables is a separate, second explicit step and is not offered
by this API — re-enabling the module restores access losslessly. Each
tenant's data for the module is removed only by that tenant's explicit,
confirmed purge (planned), never as a side effect of uninstalling.

```bash
curl -X POST -H "Authorization: Bearer $PLATFORM_TOKEN" \
  -H "Content-Type: application/json" -d '{}' \
  "$BASE/api/v1/platform/modules/crm/uninstall?preview=true"
curl -X POST -H "Authorization: Bearer $PLATFORM_TOKEN" \
  -H "Content-Type: application/json" -d '{"confirm": "crm"}' \
  $BASE/api/v1/platform/modules/crm/uninstall
```

Uninstalling while installed dependents remain answers `409` (uninstall
dependents first), and the kernel is never a module operation (`core` is rejected). Invalid module
names are rejected before they reach the filesystem or SQL.

## Runtime installs: Python requirements and system libraries

Build-time (`erp build`) decides what a process can load; runtime (this API)
decides what is installed in the database and enabled per tenant
(ARCHITECTURE.md §9.15). Installing a module at runtime works in two layers:

- **Python requirements** install into a module-specific directory on the
  module store (`$JUSTERP_MODULE_STORE/<module>/lib`). API and worker
  processes must share the store through a persistent volume (the generated
  compose file mounts a shared `module-store` volume into both; the same
  applies to any Helm/Kubernetes deployment) — the API installs there, the
  worker reads from there, and a container replacement must not lose it.
  Both processes add every trusted `<store>/*/lib` to `sys.path` during
  discovery, before any module code loads, so the next rolling reload
  (restart the `api`/`worker` replicas one by one) picks the new code up
  with no rebuild. Installs resolve the module's full locked closure from
  the platform lock (same versions and hashes the image build used),
  already-installed platform libraries are reused, binaries only
  (`--only-binary`, so no setup scripts run), and the installer runs with
  a scrubbed environment (no database URLs or secrets). A version drift
  between the environment and the lock fails loudly instead of shadowing
  the platform's libraries.
- **System libraries cannot be installed at runtime.** The preview
  (`?preview=true`) and the job both validate `system_dependencies`
  (`debian`) and `available_when: [{system_library: ...}]` and refuse
  with a precise message naming the missing Debian packages or shared
  libraries when they are absent. Python imports declared via
  `available_when: [{python_import: ...}]` are verified after the pip
  step instead: a still-failing import fails the job with the rebuild
  hint. Rebuild the backend image with the module included (`erp build`
  installs system packages for the selected modules only) and roll out
  the new image.

Limits: runtime Python installs are per-module (no shared upgrade) and need
a rolling restart to take effect (entry points are discovered from
`sys.path`); system libraries always need a rebuild.

On Kubernetes, mount the same persistent volume at the store mount path
(`mountPath: /data/module-store`) into both the `api` and `worker`
deployments and make it writable by the app user. Do not rely on
`fsGroup`: a group-writable store directory fails the ownership check
and is ignored (a world-writable `/tmp` fallback is never trusted).
Instead run the pods as the owning uid with an initContainer that runs
`chown -R <uid> /data/module-store && chmod 0755 /data/module-store`
before the app containers start. The backend image creates the directory
owned by `app` with mode `0755`, so a Docker **named volume** mounted over
that path inherits the image's ownership and works as-is. A Kubernetes
persistent volume claim is provisioned empty and root-owned, so it needs
the one-time chown (or a storage class that applies the pod's uid). The hosted service
grows by adding vetted modules at runtime within these limits; self-hosted
installs normally choose modules at build time and may add trusted modules
at runtime the same way. Uninstalling a module also removes its directory
from the module store.

When the module ships a frontend bundle (`frontend/dist/bundle.json`,
built with `pnpm --filter <pkg> build:bundle`), the install/upgrade
job validates it — manifest, platform range, every file hash, then
the Ed25519 signature — publishes it into the bundle store
(`$JUSTERP_FRONTEND_BUNDLES_DIR`) and records it in
`meta.frontend_bundle`; a bad bundle fails the job. Tenants that
enable the module then load its UI at runtime with no rebuild; the
bundle's `navigation` entries merge into
`GET /api/v1/meta/navigation`, and uninstall removes the files and
the record. Only installed modules are ever served, as immutable
long-cache static files under
`/api/v1/frontend-modules/{module}/{version}/{path}`.

## Health

`GET /api/v1/platform/health` reports database reachability plus
platform-level counts (installed modules, tenants) for load balancers and
monitors.
