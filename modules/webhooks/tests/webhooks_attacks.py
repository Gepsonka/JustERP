"""Attacks on the webhook routes (``isolation_kit``, issue #458)."""

from __future__ import annotations

from typing import Any

from cryptography.fernet import Fernet
from erp_webhooks import delivery
from erp_webhooks.config import get_webhook_settings
from isolation_kit import Attack, Call, Company, IdlessJob, Job, NoIds, Prepared

API = "/api/v1/webhooks"
#: A subscription's secret is stored encrypted.
ENVIRONMENT = {"JUSTERP_WEBHOOK_SECRET_KEY": Fernet.generate_key().decode()}
#: Read once per process: dropped so the key is seen, and again when it is gone.
CACHES = (get_webhook_settings,)
#: What the delivery job sent, instead of a request to the target.
POSTED: list[Any] = []


def _keep_request(target: str, *_args: Any, **_kwargs: Any) -> tuple[int, bytes]:
    POSTED.append(target)
    return 200, b""


PATCHES = ((delivery, "deliver_checked", _keep_request),)


def _body(c: Company) -> dict[str, Any]:
    return {
        "title": c.unique("hook-"),
        "target_url": f"https://{c.marker.lower()}.example.com/hook",
        "event_types": ["*"],
    }


async def subscription(c: Company) -> str:
    made = await c.ok("POST", f"{API}/subscriptions", json=_body(c))
    return str(made["id"])


async def _delivery(c: Company) -> tuple[str, str]:
    """A subscription of its own with one queued delivery."""
    hook = await subscription(c)
    sent = await c.ok("POST", f"{API}/subscriptions/{hook}/test")
    return hook, str(sent["delivery_id"])


async def _one(c: Company) -> Prepared:
    return Prepared(
        ids={"subscription": await subscription(c)},
        call=lambda i: Call(path={"subscription_id": i["subscription"]}),
    )


async def _deliveries(c: Company) -> Prepared:
    hook, _made = await _delivery(c)
    return Prepared(
        ids={"subscription": hook},
        call=lambda i: Call(path={"subscription_id": i["subscription"]}),
    )


async def _redeliver(c: Company) -> Prepared:
    _hook, made = await _delivery(c)
    return Prepared(
        ids={"delivery": made}, call=lambda i: Call(path={"delivery_id": i["delivery"]})
    )


async def _event_types(c: Company) -> Prepared:
    return Prepared(call=lambda _i: Call())


async def _new(c: Company) -> Prepared:
    body = _body(c)
    return Prepared(call=lambda _i: Call(json=body))


ROUTES = [
    Attack(f"GET {API}/subscriptions/{{subscription_id}}/deliveries", _deliveries),
    Attack(f"POST {API}/subscriptions/{{subscription_id}}/secret/rotate", _one),
    Attack(f"POST {API}/subscriptions/{{subscription_id}}/test", _one),
    Attack(f"POST {API}/deliveries/{{delivery_id}}/redeliver", _redeliver),
    NoIds(f"GET {API}/event-types", "names of events", _event_types),
    NoIds(f"POST {API}/subscriptions", "makes a subscription from text", _new),
]


async def _queued_delivery(c: Company) -> str:
    _hook, made = await _delivery(c)
    return made


JOBS = [
    Job(delivery.deliver, _queued_delivery, outbox=POSTED),
    IdlessJob(
        delivery.fanout,
        "copies the event into the company's own subscriptions; looks up nothing it names",
    ),
]
