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
web app. Keep the `/api` and `/auth` paths if you change `ingress.hosts`: the
web app's own nginx forwards them only under Compose. The sidecar's internal listener and the api's internal listener
(token claims for the sidecar, Service `<release>-api-internal`) stay inside
the cluster. Because the api's internal listener runs in each api process,
api pods run one worker process each: scale with replicas, not workers.
The chart mounts a writable `/run` and `/var/cache/nginx` into the web pods, so
they also run with a read-only file system. Their nginx looks for the Compose
names `api` and `auth` and logs every few seconds that it can't find them; on
Kubernetes that means nothing. See the [chart README](https://github.com/Gepsonka/JustERP/tree/master/deploy/helm/justerp#readme)
for the full values reference.

## Database

PostgreSQL stays external: any Postgres 17 (self-managed, RDS, Cloud SQL,
Neon, ...) with the `pgcrypto` extension available.

JustERP uses two databases on that instance: the main database
(`justerp`) and the identity database (`justerp_identity`: the sign-in
service's users, sessions and signing keys).

The api, the workers and the `migrate` hook connect with one application
role (`database.url`, `DATABASE_URL` in the pods). Use a dedicated role
that owns both databases and is not a superuser. The `migrate` hook applies
the platform migrations, then the identity database's (on `DATABASE_URL`'s
database name plus `_identity`, or `database.identityUrl`), then the module
migrations, with that role. Which part of the backend may reach which
tables is enforced in the backend, not by Postgres grants.

The auth sidecar is the only service that connects to the identity
database at run time, with its own role, `erp_auth` (`database.authUrl`,
a URL naming the identity database; grants on its identity tables only).
**Create the role with a strong password and both databases before the
first install**, connected as a role allowed to create roles and
databases. The identity migration only creates `erp_auth` when it is
missing (and then with the local-development password `postgres`); an
existing role keeps your password:

```sql
-- As a role with CREATEROLE and CREATEDB, before `helm install`:
CREATE ROLE justerp  LOGIN PASSWORD '<strong secret>';
CREATE ROLE erp_auth LOGIN PASSWORD '<strong secret>';
CREATE DATABASE justerp          OWNER justerp;
CREATE DATABASE justerp_identity OWNER justerp;
```

`erp_auth` may then connect to the identity database only. The migrate
job does that for you: the identity migration revokes `PUBLIC`'s `CONNECT`
on the identity database and grants it to `erp_auth`, and platform
migration `0005_privileges.sql` revokes `PUBLIC`'s `CONNECT` on
the main database and grants it to the application role.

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
  --from-literal=s3SecretKey='…' \
  --from-literal=webhookSecretKey="$(openssl rand -base64 32 | tr '+/' '-_')"
kubectl create secret generic justerp-auth \
  --from-literal=databaseUrl='postgresql://erp_auth:…@…/justerp_identity' \
  --from-literal=AUTH_SECRET="$(openssl rand -hex 32)" \
  --from-literal=AUTH_INTERNAL_SECRET="$(openssl rand -hex 32)"
```

`webhookSecretKey` encrypts the signing secrets of outgoing
[webhooks](../administration/webhooks.md#the-servers-key). The pods start without
it, but webhooks can then not be created or sent. To use a Secret of your own, set
`webhooks.secretKey.existingSecret`. With `externalSecrets.enabled: true` your store
must hold the key as well; without webhooks set
`externalSecrets.backend.webhookSecretKey: null`.

For object storage, point `s3` at any S3 endpoint or enable the bundled
RustFS subchart (`rustfs.enabled: true`). Browsers upload and download files directly
there. The subchart's service has no address outside the cluster, so with it add an
ingress route to the service `<release>-rustfs`, port 9000, and set
`s3.publicUrl` to the route's address and `rustfs.corsAllowedOrigins` to the app's
address. More in [Files](self-hosting.md#files).

The mail relay is `auth.smtp`; the sign-in service and the workers use the same one.

## Settings of modules

The chart has no value of its own for a setting of a module. Add it under
`extraEnv`, in the form of a container's `env` (`value`, or `valueFrom` for a
Secret). The api, worker and migrate pods get it, the sign-in service doesn't:

```yaml
extraEnv:
  - name: JUSTERP_WEBHOOK_ALLOW_HOSTS
    value: receiver.internal,10.20.0.0/16
  - name: TRANSFER_MAX_IMPORT_ROWS
    value: "20000" # quoted: a value is always a text
```

A Secret named in `valueFrom` must exist before you install, because the
`migrate` Job runs first and needs it.

Don't repeat a name the chart sets itself, such as `DATABASE_URL`: the cluster
then takes the last one, which is yours, or refuses the change. The settings
are listed under [Configuration](self-hosting.md#configuration).

## Worker health

Each worker pod answers `/health` and `/ready` on port 8004, for the kubelet
only. While the database is away the pods aren't ready; they wait and go on by
themselves. A pod that a faulty job blocks for five minutes ends itself, and
Kubernetes restarts its container. More in
[When the database is away](self-hosting.md#when-the-database-is-away).

## Stopping workers

A rollout sends each worker `SIGTERM`. The worker takes no new work and lets
the job in hand finish for `workerShutdownGraceSeconds` (default 5); a job
that needs longer is rolled back and retried by another pod. The pods'
`terminationGracePeriodSeconds` follows the value: 30 seconds, or the grace
period plus 10 when that is more. Raise the value if your jobs routinely run
longer and should not be restarted by a deploy.

The api and the workers log to stderr (`kubectl logs`); `logLevel` (default
`INFO`) sets the level.

To withdraw a signing key at once, see
[Withdrawing a signing key](self-hosting.md#withdrawing-a-signing-key).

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
