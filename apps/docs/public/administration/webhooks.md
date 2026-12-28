---
title: Outbound webhooks
sidebar_position: 5
---

Tenants can subscribe to business events (for example
`crm.Customer.created`) over HTTPS. Every delivery is signed with
HMAC-SHA256, retried with exponential backoff, and listed in a
per-subscription delivery log.

Only **Tenant Admins** can manage subscriptions: the feature is the
optional `webhooks` module (install it with `erp modules install
webhooks` and enable it for the tenant), and its Webhooks entry in
Core navigation opens the `webhooks.WebhookSubscription` list.

## Creating a subscription

1. Open **Webhooks → New**.
2. Enter a title and the receiver's **HTTPS** URL.
3. Tick the event types to receive, or `*` for all of them. The list
   comes from `GET /api/v1/webhooks/event-types` and reflects the event
   types the outbox really emits (`{entity}.created`,
   `{entity}.updated`, `{entity}.submitted`, `{entity}.cancelled`,
   `{entity}.deleted`, plus custom `ctx.emit` events).
4. Save. The API returns the signing secret **once** — copy it into the
   receiver now; it is never shown again. (Subscriptions created through
   the generic resource API start without a secret: open the form's
   delivery panel and choose **Provision secret**.)

Rotate a secret at any time from the delivery panel (**Rotate secret**);
the new secret is shown once. Each rotation invalidates the previous
secret immediately, so update the receiver first when a zero-downtime
rotation matters. Disabling or deleting a subscription parks its
pending deliveries as dead — a disabled subscription delivers nothing.

## The server's key

Webhooks need a key on the server, `JUSTERP_WEBHOOK_SECRET_KEY`: it encrypts the
signing secrets in the database. Whoever runs the server sets it once, for the API
and the worker alike (see
[Self-hosting](../deployment/self-hosting.md#configuration) and
[Kubernetes](../deployment/kubernetes.md#secrets)):

```bash
openssl rand -base64 32 | tr '+/' '-_'
```

- **No key, or one that is not valid:** the subscription form says so. You can save
  the subscription, but only without a signing secret, so it sends nothing until the
  key is set and you choose **Provision secret**. Secrets can't be provisioned or
  rotated; `POST /api/v1/webhooks/subscriptions`, which makes a secret at once, answers
  with a `503` (`feature_unavailable`). The worker names the variable in its log when it
  starts. Everything else works.
- **The key was changed or lost:** the stored secrets can't be read any more, and
  nothing can bring them back but the old key. The subscription form says so. Choose
  **Rotate secret** on each subscription and give the new secret to its receiver.
- **Deliveries in the meantime** count as failed attempts, with the reason in the
  delivery log. They are tried again on the usual schedule, so those of the last
  hours still arrive once the key is back or the secret is rotated.

## Verifying deliveries

Every POST carries:

| Header            | Value                                                       |
| ----------------- | ----------------------------------------------------------- |
| `X-ERP-Signature` | `t=<unix seconds>,v1=<hex HMAC-SHA256 of "<t>.<raw body>">` |
| `X-ERP-Event`     | the event type, e.g. `crm.Customer.created`                 |
| `X-ERP-Delivery`  | stable delivery id, identical across retries                |

Reject any delivery whose timestamp is more than **5 minutes** from now
(replay window), then compare the digest in constant time:

```python
import hashlib
import hmac
import time


def verify(secret: bytes, body: bytes, signature: str) -> None:
    timestamp_raw, _, digest = signature.partition(",v1=")
    assert timestamp_raw.startswith("t="), "malformed signature"
    timestamp = int(timestamp_raw[2:])
    assert abs(time.time() - timestamp) <= 300, "replay window"
    expected = hmac.new(secret, f"{timestamp}.".encode() + body, hashlib.sha256)
    assert hmac.compare_digest(expected.hexdigest(), digest), "bad signature"
```

```javascript
import { createHmac, timingSafeEqual } from "node:crypto";

export function verify(secret, body, signature) {
  const [tPart, vPart] = signature.split(",v1=");
  if (!tPart?.startsWith("t=") || !vPart) throw new Error("malformed signature");
  const timestamp = Number(tPart.slice(2));
  if (Math.abs(Date.now() / 1000 - timestamp) > 300) throw new Error("replay window");
  const expected = createHmac("sha256", secret).update(`${timestamp}.`).update(body).digest("hex");
  if (!timingSafeEqual(Buffer.from(expected), Buffer.from(vPart))) {
    throw new Error("bad signature");
  }
}
```

The canonical body is size-capped (256 KiB): oversized payloads are
replaced with a `{"payload": {"truncated": true, ...}}` stub, so a large
document can never exhaust a receiver. Dedupe on `X-ERP-Delivery`:
delivery is at-least-once, and retries reuse the same id.

## Retries and the delivery log

A failed attempt (network error, timeout, HTTP 429 or 5xx) is retried
with full-jitter exponential backoff; HTTP 4xx other than 429 is
terminal. The ceilings between attempts:

| Attempt | 1   | 2   | 3   | 4   | 5   | 6   | 7   | 8   |
| ------- | --- | --- | --- | --- | --- | --- | --- | --- |
| Ceiling | 30s | 2m  | 10m | 30m | 1h  | 2h  | 6h  | 12h |

After the 9th attempt the delivery is `dead`. The subscription form's
**Webhook deliveries** panel lists recent deliveries with status,
attempts, response code and the truncated error; **Send test event**
posts a `webhooks.test` delivery to prove the receiver works, and
**Redeliver** resets a failed or dead delivery to pending under the same
delivery id. Terminal rows are retained for 90 days.

A delivery that could not be made within 24 hours of its time, for example
because the worker was not running, is not sent any more. It is `dead`, and its
error begins with `expired:`. Use **Redeliver** to send it after all.

A worker makes three deliveries at a time, and one per company. Each receiver
that does not answer holds one of these places for 10 seconds, so many of them
delay everybody's deliveries, though no other work.

## Receiver requirements

- Serve **HTTPS** with a valid certificate. Plain HTTP is refused
  everywhere except explicit development setups.
- Be reachable under a public address. For a receiver in your own network, whoever
  runs the server lists its host name in `JUSTERP_WEBHOOK_ALLOW_HOSTS`
  (comma-separated; an address or a range such as `10.20.0.0/16` works too). Then
  every administrator who can create a webhook can send to it.
- Respond within 10 seconds, with the whole answer: a receiver that is still
  sending then counts as a timeout. Redirects are never followed.
- Answer 2xx on success, 429 or 5xx to ask for a retry, anything else
  to stop retries for that delivery.
- Keep secrets in a secret manager, never in code or logs.
