---
title: Kubernetes
sidebar_position: 5
---

Deploy a distribution built by `erp build` to Kubernetes with the
`deploy/helm/justerp` chart: `api` Deployment + HPA, one `worker`
Deployment per queue pool, the `auth` sidecar Deployment (sign-in,
sessions, recovery mail, the token keys), `web` Deployment, a `migrate`
Job that runs before new pods take traffic, Ingress with TLS, probes on
`/health`, and PodDisruptionBudgets.

## Install

```bash
erp build --out ./build
helm install justerp deploy/helm/justerp \
  -f build/helm-values.yaml \
  -f my-env-values.yaml
```

`build/helm-values.yaml` is generated: images (backend, web, auth),
modules, and module defaults. `my-env-values.yaml` is yours: the public URL
(`publicUrl`, which the sidecar issues tokens for as `<publicUrl>/auth`),
S3, host, TLS, the sidecar's SMTP relay. The ingress routes `/api` to the
api, `/auth` to the sidecar's public listener and everything else to the
web app; the sidecar's internal listener stays inside the cluster.
See the [chart README](https://github.com/Gepsonka/JustERP/tree/master/deploy/helm/justerp#readme)
for the full values reference.

## Database

PostgreSQL stays external: any Postgres 17 (self-managed, RDS, Cloud SQL,
Neon, ...) with the `pgcrypto` extension available. The `migrate` hook
connects with the owner URL and applies the platform migrations, then the
module migrations.

**Create the three login roles with strong passwords before the first
install**, connected as that owner role. The platform migrations only
create `erp_engine`, `erp_worker` and `erp_auth` when they are missing (and
then with the local-development password `postgres`); existing roles keep
your passwords:

```sql
-- As the owner role the migrate URL uses, before `helm install`:
CREATE ROLE erp_engine LOGIN NOBYPASSRLS PASSWORD '<strong secret>';
CREATE ROLE erp_worker LOGIN NOBYPASSRLS PASSWORD '<strong secret>';
CREATE ROLE erp_auth   LOGIN NOBYPASSRLS PASSWORD '<strong secret>';
```

Put the role URLs in the Secrets below. Behind PgBouncer use transaction
mode.

### Owner connection for the api (opt-in)

A few platform paths run on the owner connection, like the CLI: runtime
module installs, module catalog changes and runtime frontend bundles. By
default the api pods get **no** owner URL, and those paths answer `503`
`feature_unavailable` ("no owner database connection configured"); modules
built into the image work as usual. Setting `database.ownerUrl` enables
them, at the cost of owner privileges in every api pod (a compromised api
pod could then bypass row-level security). The owner URL is the migrate
one, so the simplest setting, ExternalSecrets included, is:

```yaml
database:
  ownerUrl:
    existingSecret: { name: justerp-migrate, key: databaseUrl }
```

## Secrets

Secrets are never in values. Pre-create them (key names are
configurable; or set `externalSecrets.enabled: true` with External
Secrets Operator installed):

```bash
kubectl create secret generic justerp-backend \
  --from-literal=engineUrl='postgresql://erp_engine:…@…/justerp' \
  --from-literal=workerUrl='postgresql://erp_worker:…@…/justerp' \
  --from-literal=s3AccessKey='…' \
  --from-literal=s3SecretKey='…'
kubectl create secret generic justerp-auth \
  --from-literal=databaseUrl='postgresql://erp_auth:…@…/justerp' \
  --from-literal=AUTH_SECRET="$(openssl rand -hex 32)" \
  --from-literal=AUTH_INTERNAL_SECRET="$(openssl rand -hex 32)"
kubectl create secret generic justerp-migrate \
  --from-literal=databaseUrl='postgresql://postgres:…@…/justerp'
```

For object storage, point `s3` at any S3 endpoint or enable the bundled
RustFS subchart (`rustfs.enabled: true`).

## Upgrade

```bash
helm upgrade justerp deploy/helm/justerp \
  -f build/helm-values.yaml \
  -f my-env-values.yaml
```

The `migrate` Job re-runs first as a pre-upgrade hook (platform
migrations, then modules); Helm waits for
it before the new pods roll out. Schema changes must still follow the
expand/contract rule. One release per customer gives a
[dedicated tenant tier](../administration/modules.md)-style deployment
pointing at that customer's database.
