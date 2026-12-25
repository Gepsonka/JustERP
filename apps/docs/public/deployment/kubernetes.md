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
Neon, ...) with the `pgcrypto` extension available.

The api, the workers and the `migrate` hook connect with one application
role (`database.url`, `DATABASE_URL` in the pods). Use a dedicated role
that owns the database and is not a superuser. The `migrate` hook applies
the platform migrations, then the module migrations, with that role.
Which part of the backend may reach which tables is enforced in the
backend, not by Postgres grants.

The auth sidecar connects with its own role, `erp_auth` (`database.authUrl`,
grants on the `identity` schema only). **Create it with a strong password
before the first install**, connected as a role allowed to create roles. The platform
migrations only create `erp_auth` when it is missing (and then with the
local-development password `postgres`); an existing role keeps your
password:

```sql
-- As a role with CREATEROLE, before `helm install`:
CREATE ROLE erp_auth LOGIN PASSWORD '<strong secret>';
```

Put the role URLs in the Secrets below. Behind PgBouncer use transaction
mode.

## Secrets

Secrets are never in values. Pre-create them (key names are
configurable; or set `externalSecrets.enabled: true` with External
Secrets Operator installed):

```bash
kubectl create secret generic justerp-backend \
  --from-literal=databaseUrl='postgresql://justerp:…@…/justerp' \
  --from-literal=s3AccessKey='…' \
  --from-literal=s3SecretKey='…'
kubectl create secret generic justerp-auth \
  --from-literal=databaseUrl='postgresql://erp_auth:…@…/justerp' \
  --from-literal=AUTH_SECRET="$(openssl rand -hex 32)" \
  --from-literal=AUTH_INTERNAL_SECRET="$(openssl rand -hex 32)"
```

For object storage, point `s3` at any S3 endpoint or enable the bundled
RustFS subchart (`rustfs.enabled: true`).

## Stopping workers

A rollout sends each worker `SIGTERM`. The worker takes no new work and lets
the job in hand finish for `workerShutdownGraceSeconds` (default 5); a job
that needs longer is rolled back and retried by another pod. The pods'
`terminationGracePeriodSeconds` follows the value: 30 seconds, or the grace
period plus 10 when that is more. Raise the value if your jobs routinely run
longer and should not be restarted by a deploy.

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
