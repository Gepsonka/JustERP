---
title: "Remote modules"
sidebar_position: 5
---

# Remote modules

Calling another deployment's module over HTTPS: the SDK, the manifest,
webhook verification — and what is not built yet. Remote modules let a
partner host a capability (a tax engine, a carrier integration) once and
serve many tenants, without shipping Python into the tenant's image.

:::warning Not yet supported end to end

The deploy manifest accepts `remote_modules: [{url}]` and the SDK below
is real and tested, but there is no `register-remote` flow, no
validation webhooks, no managed entities and no request proxying yet.
Do not plan a launch on remote modules — build an in-process module
([authoring guide](../authoring/index.md)) and track the remote-phase
issues for migration. What exists today is documented here so you can
prototype the partner side early.
:::

Covered by `packages/erp-remote-sdk/tests/test_security.py`.

## The SDK

`packages/erp-remote-sdk` (`erp_remote_sdk`) is dependency-free on the
partner side. It exports two things:

- `RemoteModuleManifest` — the module descriptor: `name`, `title`,
  `version`, `base_url`. Extra fields are forbidden, so a manifest from
  a newer SDK fails loudly instead of being half-understood.
- `verify_signature(secret, body, signature, timestamp, tolerance_s=300)`
  — HMAC-SHA256 verification of webhook deliveries. The signature is the
  hex digest over `timestamp + "." + body`; deliveries older than
  `tolerance_s` seconds are rejected even with a valid signature.

```python
from erp_remote_sdk import RemoteModuleManifest, verify_signature

manifest = RemoteModuleManifest(
    name="acme_tax",
    title="Acme tax engine",
    version="0.1.0",
    base_url="https://tax.acme.example",
)


def on_webhook(secret: str, body: bytes, signature: str, timestamp: str) -> None:
    """Reject forged or replayed deliveries before touching business logic."""
    verify_signature(secret, body, signature, timestamp)  # raises on failure
```

Keep the shared `secret` out of code, logs and error messages — it is a
credential like any other.

In the payload of an `updated` event, `values` holds the fields the save
touched. A field that was emptied is there as `null` (a table or attachments as
`[]`); one that was not sent is missing.

## Trust

Module manifests carry a `trust` field: `first_party` for code that
ships in the image, `remote` for modules served over the network.
`erp modules install` refuses to install a `remote` manifest as local
code: remote modules are declared in the distribution, not installed:

```yaml
remote_modules:
  - url: https://tax.acme.example/manifest.json
```

`erp build` records the declaration in the image so the deployment
knows which remote capabilities it may call. The manifest document at
the URL is the same `RemoteModuleManifest` shape the SDK validates.

## What is still missing

For the record, so nobody builds on a plan: when the remote phase
lands, the platform will fetch the manifest at deploy time, register
validation webhooks for the remote entities, proxy document calls with
the tenant context, and store remote-owned rows as managed entities
(`rm_<module>` tables). None of that exists today — `module_routers.py`
mounts in-process routers only, and there is no `erp modules
register-remote` command.
