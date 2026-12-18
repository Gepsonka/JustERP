"""Metadata contract for the optional webhooks module (issue #222).

The module ships exactly one entity (``webhooks.WebhookSubscription`` on
``webhooks.webhook_subscription``) with Tenant Admin grants: the signing
secret table deliberately has no metadata entity, so the generic read API
can never return ciphertext.
"""

from __future__ import annotations

from pathlib import Path

from erp_core.metadata.sync import load_module_metadata

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_load_webhooks_subscription() -> None:
    metadata = load_module_metadata("webhooks", REPO_ROOT)
    assert metadata.module == "webhooks"
    assert [entity.key for entity in metadata.entities] == ["webhooks.WebhookSubscription"]
    entity = metadata.entities[0]
    assert entity.table_name == "webhooks.webhook_subscription"
    assert entity.label == "Webhook subscription"
    assert {item.fieldname for item in metadata.fields} == {
        "title",
        "target_url",
        "event_types",
        "active",
    }
    assert metadata.views == ()
