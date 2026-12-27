"""Configuration as code: export, diff, apply (issues #106, #224).

Owned by the optional ``config_as_code`` module: the engine (export,
canonical form, diff/plan, apply) runs against the branch database with
two tenants in one deployment. The source tenant is configured through
the validated write path (a hand-written desired state applied with
:func:`apply_plan`, never raw inserts), the export is applied to an
EMPTY second tenant, and the per-entity compiled-metadata hashes of both
tenants are compared (equal). Re-applying the same export plans zero
actions.

Every kind the registry ships is covered by the shared fixture
(kernel-owned kinds plus the ``webhooks`` contribution, resolved from
the installed modules); user assignments (memberships, profile
assignments, user permissions, shares) are proven to stay out of the
export.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from erp_config_as_code.engine import (
    apply_plan,
    compute_metadata_hashes,
    export_tenant,
    parse_desired,
    plan_for_apply,
)
from erp_config_as_code.files import export_to_dir, load_from_dir
from erp_core import errors
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.testing import create_identity_user, delete_identity_user
from erp_core.testing.schema import create_entity_table

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
ENGINE_DSN = os.environ.get(
    "DATABASE_URL",
    "postgresql://postgres:postgres@127.0.0.1:55433/justerp",
)

pytestmark = pytest.mark.db

SECRET_VAR = "WEBHOOK_SECRET_WH_TEST"
SRC_SECRET = "src-secret-value-abc123"
TGT_SECRET = "tgt-secret-value-xyz789"

PERMISSION_RIGHTS = (
    "read",
    "write",
    "create",
    "delete",
    "submit",
    "cancel",
    "amend",
    "email",
    "report",
    "import",
    "export",
    "print",
    "share",
    "set_user_permissions",
)


def _permission_payload(**granted: bool) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "entity": "crm.Customer",
        "role": "Tenant Admin",
        "permlevel": 0,
        "if_owner": False,
    }
    for right in PERMISSION_RIGHTS:
        payload[right] = bool(granted.get(right, False))
    return payload


def _desired_config() -> dict[str, Any]:
    """Hand-written desired state covering every kind the registry ships."""
    return {
        "format_version": 1,
        "kinds": {
            "modules": [{"module": "crm"}],
            "roles": [
                {"name": "Tenant Admin", "description": "Full access"},
                {"name": "Support", "description": "Support desk"},
            ],
            "role_profiles": [{"name": "Support Leads", "description": None, "roles": ["Support"]}],
            "module_profiles": [
                {"name": "No CRM", "description": None, "blocked_modules": ["crm"]}
            ],
            "customizations": [
                {
                    "target": "crm.Customer",
                    "kind": "custom_field",
                    "payload": {"name": "x_note", "type": "data", "label": "Note"},
                },
                {
                    "target": "crm.Customer",
                    "kind": "property_override",
                    "payload": {
                        "field": "phone",
                        "property": "label",
                        "value": "Phone number",
                    },
                },
                {
                    "target": "crm.Customer",
                    "kind": "naming_override",
                    "payload": {"series": "CUST2-.#####"},
                },
                {
                    "target": "crm.Customer.form",
                    "kind": "view_patch",
                    "payload": {"operations": [{"op": "hide", "ref": "f_phone"}]},
                },
                {
                    "target": "crm.Customer",
                    "kind": "permission_rule",
                    "payload": _permission_payload(read=True, write=True, create=True),
                },
                {
                    "target": "crm.Customer",
                    "kind": "record_rule",
                    "payload": {
                        "entity": "crm.Customer",
                        "roles": ["Support"],
                        "apply_to": ["read"],
                        "filter": {"field": "owner_id", "op": "=", "value": "$user.id"},
                    },
                },
                {
                    "target": "theme",
                    "kind": "theme",
                    "payload": {
                        "id": "test",
                        "name": "Test",
                        "extends": "justerp",
                        "colors": {"primary": {"light": "#1d4f91", "dark": "#7fb0f0"}},
                    },
                },
            ],
            "settings": [
                {
                    "entity": "cfg.Settings",
                    "values": {"site_name": "Acme", "max_users": 25, "custom": {}},
                }
            ],
            "webhooks": [
                {
                    "name": "WH-TEST",
                    "title": "Orders hook",
                    "target_url": "https://hooks.example.com/order",
                    "event_types": ["crm.Customer.created"],
                    "active": True,
                    "secret_ref": f"env:{SECRET_VAR}",
                }
            ],
        },
    }


async def _ensure_scratch(owner: asyncpg.Connection) -> None:
    """Scratch singleton module (catalog deployment, like ``scratch.py``)."""
    await owner.execute("DROP SCHEMA IF EXISTS cfg CASCADE")
    await owner.execute("DELETE FROM meta.field WHERE module = 'cfg'")
    await owner.execute("DELETE FROM meta.entity WHERE module = 'cfg'")
    await owner.execute("CREATE SCHEMA cfg")
    await create_entity_table(owner, "cfg", "settings", singleton=True)
    await owner.execute(
        "ALTER TABLE cfg.settings ADD COLUMN site_name text, ADD COLUMN max_users integer"
    )
    await owner.execute(
        "INSERT INTO meta.entity"
        " (key, module, table_name, label, is_singleton, naming_rule, definition)"
        " VALUES ('cfg.Settings', 'cfg', 'cfg.settings', 'Cfg Settings', true,"
        ' \'{"series": "CFG-SETTINGS"}\'::jsonb, $1::jsonb)',
        (
            '{"entity": "Settings", "fields": ['
            '{"name": "site_name", "type": "data"},'
            '{"name": "max_users", "type": "int"}]}'
        ),
    )
    await owner.execute(
        "INSERT INTO meta.field (entity_key, fieldname, module, fieldtype, label)"
        " VALUES ('cfg.Settings', 'site_name', 'cfg', 'data', 'Site name'),"
        " ('cfg.Settings', 'max_users', 'cfg', 'int', 'Max users')",
    )


async def _drop_scratch(owner: asyncpg.Connection) -> None:
    await owner.execute("DELETE FROM meta.field WHERE module = 'cfg'")
    await owner.execute("DELETE FROM meta.entity WHERE module = 'cfg'")
    await owner.execute("DROP SCHEMA IF EXISTS cfg CASCADE")


async def _delete_tenant(owner: asyncpg.Connection, tenant_id: UUID) -> None:
    await owner.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", tenant_id)
    await owner.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tenant_id)
    user_ids = await owner.fetch(
        'SELECT id FROM core."user" WHERE active_tenant_id = $1', tenant_id
    )
    # `core."user".active_tenant_id` has no ON DELETE CASCADE: user rows
    # must go before the tenant itself, otherwise the delete fails and the
    # tenant leaks into later suites (issue #224: the user-assignments test
    # leaves users behind).
    await owner.execute('DELETE FROM core."user" WHERE active_tenant_id = $1', tenant_id)
    await owner.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
    for row in user_ids:
        await delete_identity_user(owner, row["id"])


@pytest_asyncio.fixture
async def env(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[SimpleNamespace]:
    monkeypatch.setenv("JUSTERP_WEBHOOK_SECRET_KEY", Fernet.generate_key().decode())
    owner = await asyncpg.connect(ADMIN_DSN)
    engine = await asyncpg.connect(ENGINE_DSN)
    await _ensure_scratch(owner)
    invalidate_all_cached()
    created: list[UUID] = []

    async def make_tenant(suffix: str) -> UUID:
        tenant_id = uuid.uuid4()
        slug = f"cfg106-{suffix}-{tenant_id.hex[:10]}"
        await owner.execute(
            "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
            tenant_id,
            f"CFG106 {suffix}",
            slug,
        )
        created.append(tenant_id)
        return tenant_id

    try:
        yield SimpleNamespace(owner=owner, engine=engine, make_tenant=make_tenant)
    finally:
        for tenant_id in created:
            with contextlib.suppress(Exception):
                await _delete_tenant(owner, tenant_id)
        with contextlib.suppress(Exception):
            await _drop_scratch(owner)
        invalidate_all_cached()
        await engine.close()
        await owner.close()


async def _configure_source(env: SimpleNamespace, tenant_id: UUID) -> None:
    """Configure the source tenant through the validated write path."""
    desired = parse_desired(_desired_config())
    plan = await plan_for_apply(
        env.engine, tenant_id=tenant_id, desired=desired, secrets={SECRET_VAR: SRC_SECRET}
    )
    assert not plan.errors, plan.errors
    report = await apply_plan(
        env.engine, tenant_id=tenant_id, plan=plan, secrets={SECRET_VAR: SRC_SECRET}
    )
    assert report.ok, report.errors


def _kinds_snapshot(config: Any) -> dict[str, list[tuple[str, str]]]:
    return {
        kind: sorted((item.identifier, str(item.fingerprint)) for item in items)
        for kind, items in config.kinds.items()
    }


async def test_export_apply_reproduces_compiled_metadata(env: SimpleNamespace) -> None:
    """Acceptance 1: staging export applied to an empty tenant, hashes equal."""
    source_id = await env.make_tenant("src")
    target_id = await env.make_tenant("dst")
    await _configure_source(env, source_id)

    exported = await export_tenant(env.engine, tenant_id=source_id)
    plan = await plan_for_apply(
        env.engine, tenant_id=target_id, desired=exported, secrets={SECRET_VAR: TGT_SECRET}
    )
    assert not plan.errors, plan.errors
    assert plan.has_changes
    report = await apply_plan(
        env.engine, tenant_id=target_id, plan=plan, secrets={SECRET_VAR: TGT_SECRET}
    )
    assert report.ok, report.errors

    source_hashes = await compute_metadata_hashes(env.engine, tenant_id=source_id)
    target_hashes = await compute_metadata_hashes(env.engine, tenant_id=target_id)
    assert source_hashes.keys() == target_hashes.keys()
    assert source_hashes, "no entities hashed"
    for entity_key, digest in source_hashes.items():
        assert target_hashes[entity_key] == digest, f"compiled {entity_key} differs"

    # Every kind round-tripped (identifiers and fingerprints, modulo metadata).
    re_exported = await export_tenant(env.engine, tenant_id=target_id)
    assert _kinds_snapshot(re_exported) == _kinds_snapshot(exported)


async def test_reapply_is_noop(env: SimpleNamespace) -> None:
    """Acceptance 2: re-applying the same export plans zero actions."""
    source_id = await env.make_tenant("src")
    target_id = await env.make_tenant("dst")
    await _configure_source(env, source_id)
    exported = await export_tenant(env.engine, tenant_id=source_id)

    first = await plan_for_apply(
        env.engine, tenant_id=target_id, desired=exported, secrets={SECRET_VAR: TGT_SECRET}
    )
    report = await apply_plan(
        env.engine, tenant_id=target_id, plan=first, secrets={SECRET_VAR: TGT_SECRET}
    )
    assert report.ok, report.errors

    second = await plan_for_apply(
        env.engine, tenant_id=target_id, desired=exported, secrets={SECRET_VAR: TGT_SECRET}
    )
    assert not second.errors, second.errors
    assert not second.has_changes
    assert {action.action for action in second.actions} == {"noop"}


async def test_conflict_detection_and_force(env: SimpleNamespace) -> None:
    """A target that drifted since export conflicts instead of overwriting."""
    source_id = await env.make_tenant("src")
    target_id = await env.make_tenant("dst")
    await _configure_source(env, source_id)
    exported = await export_tenant(env.engine, tenant_id=source_id)

    plan = await plan_for_apply(
        env.engine, tenant_id=target_id, desired=exported, secrets={SECRET_VAR: TGT_SECRET}
    )
    report = await apply_plan(
        env.engine, tenant_id=target_id, plan=plan, secrets={SECRET_VAR: TGT_SECRET}
    )
    assert report.ok, report.errors

    # Out-of-band drift: someone renames the Support role in the target.
    await env.owner.execute(
        "UPDATE core.role SET description = 'Drifted' WHERE tenant_id = $1 AND name = 'Support'",
        target_id,
    )
    drifted = await plan_for_apply(
        env.engine, tenant_id=target_id, desired=exported, secrets={SECRET_VAR: TGT_SECRET}
    )
    conflicts = [action for action in drifted.actions if action.action == "conflict"]
    assert [action.identifier for action in conflicts] == ["Support"]
    refused = await apply_plan(
        env.engine, tenant_id=target_id, plan=drifted, secrets={SECRET_VAR: TGT_SECRET}
    )
    assert not refused.ok
    assert any("Support" in error for error in refused.errors)

    forced = await plan_for_apply(
        env.engine,
        tenant_id=target_id,
        desired=exported,
        secrets={SECRET_VAR: TGT_SECRET},
        force=True,
    )
    assert not [action for action in forced.actions if action.action == "conflict"]
    applied = await apply_plan(
        env.engine, tenant_id=target_id, plan=forced, secrets={SECRET_VAR: TGT_SECRET}
    )
    assert applied.ok, applied.errors
    description = await env.owner.fetchval(
        "SELECT description FROM core.role WHERE tenant_id = $1 AND name = 'Support'",
        target_id,
    )
    assert description == "Support desk"


async def test_prune_removes_extra_items(env: SimpleNamespace) -> None:
    """Without prune, extras are reported; with prune, they are removed."""
    source_id = await env.make_tenant("src")
    target_id = await env.make_tenant("dst")
    await _configure_source(env, source_id)
    exported = await export_tenant(env.engine, tenant_id=source_id)

    plan = await plan_for_apply(
        env.engine, tenant_id=target_id, desired=exported, secrets={SECRET_VAR: TGT_SECRET}
    )
    report = await apply_plan(
        env.engine, tenant_id=target_id, plan=plan, secrets={SECRET_VAR: TGT_SECRET}
    )
    assert report.ok, report.errors

    await env.owner.execute(
        "INSERT INTO core.role (tenant_id, name) VALUES ($1, 'Extra')", target_id
    )
    preview = await plan_for_apply(env.engine, tenant_id=target_id, desired=exported)
    deletes = [action for action in preview.actions if action.action == "delete"]
    assert "Extra" in [action.identifier for action in deletes]
    assert not preview.has_changes  # deletes need prune
    kept = await apply_plan(env.engine, tenant_id=target_id, plan=preview)
    assert kept.ok, kept.errors
    assert (
        await env.owner.fetchval(
            "SELECT count(*) FROM core.role WHERE tenant_id = $1 AND name = 'Extra'", target_id
        )
        == 1
    )

    pruned_plan = await plan_for_apply(
        env.engine, tenant_id=target_id, desired=exported, prune=True
    )
    assert pruned_plan.has_changes
    pruned = await apply_plan(env.engine, tenant_id=target_id, plan=pruned_plan, prune=True)
    assert pruned.ok, pruned.errors
    assert (
        await env.owner.fetchval(
            "SELECT count(*) FROM core.role WHERE tenant_id = $1 AND name = 'Extra'", target_id
        )
        == 0
    )


async def test_secrets_never_exported_and_resolved_from_target(
    env: SimpleNamespace, tmp_path: Path
) -> None:
    """Secrets stay out of exports; the target resolves its own values."""
    source_id = await env.make_tenant("src")
    target_id = await env.make_tenant("dst")
    await _configure_source(env, source_id)

    exported = await export_tenant(env.engine, tenant_id=source_id)
    written = export_to_dir(exported, tmp_path / "export")
    assert written
    blob = "\n".join((tmp_path / "export" / name).read_text() for name in written)
    assert SRC_SECRET not in blob
    assert "secret_cipher" not in blob
    webhook_items = list(exported.kinds["webhooks"])
    assert len(webhook_items) == 1
    assert webhook_items[0].data["secret_ref"] == f"env:{SECRET_VAR}"

    # The plan carries the reference and its resolvability, never the value.
    plan = await plan_for_apply(
        env.engine, tenant_id=target_id, desired=exported, secrets={SECRET_VAR: TGT_SECRET}
    )
    assert not plan.errors, plan.errors
    webhook_actions = [action for action in plan.actions if action.kind == "webhooks"]
    assert webhook_actions[0].secret_ref == f"env:{SECRET_VAR}"
    assert webhook_actions[0].secret_ok
    report_text = repr(plan) + repr(
        await apply_plan(
            env.engine, tenant_id=target_id, plan=plan, secrets={SECRET_VAR: TGT_SECRET}
        )
    )
    assert SRC_SECRET not in report_text
    assert TGT_SECRET not in report_text

    # Each tenant holds its own secret; the target's decrypts to its value
    # (raw Fernet with the engine-held key read straight from the
    # environment — the same wire format the webhooks module's
    # `erp_webhooks.secrets` uses, so deliveries keep verifying).
    engine_key = os.environ["JUSTERP_WEBHOOK_SECRET_KEY"]
    source_cipher = await env.owner.fetchval(
        "SELECT k.secret_cipher FROM webhooks.webhook_secret k"
        " JOIN webhooks.webhook_subscription s ON s.id = k.subscription_id"
        " WHERE s.tenant_id = $1",
        source_id,
    )
    target_cipher = await env.owner.fetchval(
        "SELECT k.secret_cipher FROM webhooks.webhook_secret k"
        " JOIN webhooks.webhook_subscription s ON s.id = k.subscription_id"
        " WHERE s.tenant_id = $1",
        target_id,
    )
    assert Fernet(engine_key.encode()).decrypt(str(source_cipher).encode()).decode() == SRC_SECRET
    assert Fernet(engine_key.encode()).decrypt(str(target_cipher).encode()).decode() == TGT_SECRET

    # An unresolvable reference fails the plan (and apply refuses to run):
    # plan against a tenant that still needs the subscription created.
    empty_id = await env.make_tenant("empty")
    bad = await plan_for_apply(env.engine, tenant_id=empty_id, desired=exported, secrets={})
    assert bad.errors
    assert any(SECRET_VAR in error for error in bad.errors)
    refused = await apply_plan(env.engine, tenant_id=empty_id, plan=bad, secrets={})
    assert not refused.ok


async def test_hostile_config_fails_layer_atomically(env: SimpleNamespace) -> None:
    """A bad item rolls back its whole kind; earlier kinds stay applied."""
    tenant_id = await env.make_tenant("src")
    document = _desired_config()
    customs = document["kinds"]["customizations"]
    customs.append(
        {
            "target": "crm.Customer",
            "kind": "custom_field",
            "payload": {"name": "x_evil", "type": "not_a_type", "label": "Evil"},
        }
    )
    desired = parse_desired(document)
    plan = await plan_for_apply(
        env.engine, tenant_id=tenant_id, desired=desired, secrets={SECRET_VAR: SRC_SECRET}
    )
    report = await apply_plan(
        env.engine, tenant_id=tenant_id, plan=plan, secrets={SECRET_VAR: SRC_SECRET}
    )
    assert not report.ok
    assert report.failed_kind == "customizations"
    assert report.applied  # earlier layers (roles, profiles, ...) stayed applied
    count = await env.owner.fetchval(
        "SELECT count(*) FROM meta.customization WHERE tenant_id = $1", tenant_id
    )
    assert count == 0, "the failed layer must roll back entirely"

    # A permission escalation above the module ceiling is rejected too.
    document = _desired_config()
    for item in document["kinds"]["customizations"]:
        if item["kind"] == "permission_rule":
            item["payload"] = _permission_payload(
                read=True, write=True, create=True, delete=True, amend=True
            )
    desired = parse_desired(document)
    plan = await plan_for_apply(
        env.engine, tenant_id=tenant_id, desired=desired, secrets={SECRET_VAR: SRC_SECRET}
    )
    report = await apply_plan(
        env.engine, tenant_id=tenant_id, plan=plan, secrets={SECRET_VAR: SRC_SECRET}
    )
    assert not report.ok
    assert report.failed_kind == "customizations"


@pytest.mark.parametrize(("field", "value"), [("docstatus", 1), ("workflow_state", "Approved")])
async def test_lifecycle_columns_are_no_configuration(
    env: SimpleNamespace, field: str, value: Any
) -> None:
    """A configuration file must not submit or approve a document (issue #410)."""
    tenant_id = await env.make_tenant("life")
    config = _desired_config()
    settings = config["kinds"]["settings"]
    settings[0]["values"][field] = value
    config["kinds"] = {"settings": settings}
    plan = await plan_for_apply(
        env.engine, tenant_id=tenant_id, desired=parse_desired(config), secrets={}
    )
    report = await apply_plan(env.engine, tenant_id=tenant_id, plan=plan, secrets={})
    assert not report.ok
    assert field in str(report.errors)
    stored = await env.owner.fetchval(
        "SELECT count(*) FROM cfg.settings WHERE tenant_id = $1", tenant_id
    )
    assert stored == 0


async def test_user_assignments_stay_out_of_the_export(env: SimpleNamespace) -> None:
    """Memberships, profile assignments, user permissions and shares are data."""
    source_id = await env.make_tenant("src")
    target_id = await env.make_tenant("dst")
    await _configure_source(env, source_id)

    user_id = uuid.uuid4()
    await create_identity_user(env.owner, user_id, f"cfg106-{user_id.hex}@test.example")
    await env.owner.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, source_id
    )
    support_id = await env.owner.fetchval(
        "SELECT id FROM core.role WHERE tenant_id = $1 AND name = 'Support'", source_id
    )
    await env.owner.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        source_id,
        user_id,
        support_id,
    )
    profile_id = await env.owner.fetchval(
        "SELECT id FROM core.role_profile WHERE tenant_id = $1 AND name = 'Support Leads'",
        source_id,
    )
    await env.owner.execute(
        "INSERT INTO core.user_role_profile (tenant_id, user_id, profile_id) VALUES ($1, $2, $3)",
        source_id,
        user_id,
        profile_id,
    )
    await env.owner.execute(
        "INSERT INTO core.user_permission (tenant_id, user_id, entity_key, value)"
        " VALUES ($1, $2, 'crm.Customer', $3)",
        source_id,
        user_id,
        uuid.uuid4(),
    )

    exported = await export_tenant(env.engine, tenant_id=source_id)
    for kind_items in exported.kinds.values():
        for item in kind_items:
            assert user_id.hex not in repr(item.data)

    plan = await plan_for_apply(
        env.engine, tenant_id=target_id, desired=exported, secrets={SECRET_VAR: TGT_SECRET}
    )
    report = await apply_plan(
        env.engine, tenant_id=target_id, plan=plan, secrets={SECRET_VAR: TGT_SECRET}
    )
    assert report.ok, report.errors
    assert (
        await env.owner.fetchval(
            "SELECT count(*) FROM core.user_role WHERE tenant_id = $1", target_id
        )
        == 0
    )
    assert (
        await env.owner.fetchval(
            "SELECT count(*) FROM core.user_permission WHERE tenant_id = $1", target_id
        )
        == 0
    )
    assert (
        await env.owner.fetchval(
            'SELECT count(*) FROM core."user" WHERE active_tenant_id = $1', target_id
        )
        == 0
    )


async def test_apply_is_audited(env: SimpleNamespace) -> None:
    """Every applied change passes through the audit triggers like admin writes."""
    tenant_id = await env.make_tenant("src")
    await _configure_source(env, tenant_id)
    count = await env.owner.fetchval(
        "SELECT count(*) FROM audit.change_log WHERE tenant_id = $1", tenant_id
    )
    assert count
    assert count > 0


def test_parse_rejects_unknown_kind_and_version() -> None:
    with pytest.raises(errors.ValidationError):
        parse_desired({"format_version": 999, "kinds": {}})
    with pytest.raises(errors.ValidationError):
        parse_desired({"format_version": 1, "kinds": {"time_machine": []}})
    # Parsing is structural only: content is validated on apply, so a bad
    # role name parses here and fails the layer there.
    parsed = parse_desired({"format_version": 1, "kinds": {"roles": [{"name": 42}]}})
    assert parsed.kinds["roles"][0].identifier == "42"


async def test_export_directory_round_trip(env: SimpleNamespace, tmp_path: Path) -> None:
    tenant_id = await env.make_tenant("src")
    await _configure_source(env, tenant_id)
    exported = await export_tenant(env.engine, tenant_id=tenant_id)
    written = export_to_dir(exported, tmp_path / "cfg")
    assert "config.yaml" in written
    reloaded = load_from_dir(tmp_path / "cfg")
    assert _kinds_snapshot(reloaded) == _kinds_snapshot(exported)
    # Fingerprints survive the round trip, so planning is still a no-op.
    plan = await plan_for_apply(env.engine, tenant_id=tenant_id, desired=reloaded)
    assert not plan.has_changes, [
        (action.kind, action.identifier, action.action) for action in plan.actions
    ]


# ---------------------------------------------------------------------------
# Custom fields that change their type (issue #482)
# ---------------------------------------------------------------------------
def _grade(fieldtype: str | None) -> dict[str, Any]:
    items = []
    if fieldtype is not None:
        payload = {"name": "x_grade", "type": fieldtype, "label": "Grade"}
        items = [{"target": "crm.Customer", "kind": "custom_field", "payload": payload}]
    return {"format_version": 1, "kinds": {"customizations": items}}


async def _apply_grade(env: SimpleNamespace, tenant_id: UUID, fieldtype: str | None) -> Any:
    plan = await plan_for_apply(
        env.engine, tenant_id=tenant_id, desired=parse_desired(_grade(fieldtype)), prune=True
    )
    report = await apply_plan(env.engine, tenant_id=tenant_id, plan=plan, prune=True)
    stored = await env.owner.fetchval(
        "SELECT payload ->> 'type' FROM meta.customization"
        " WHERE tenant_id = $1 AND kind = 'custom_field'",
        tenant_id,
    )
    return report, stored


async def test_an_apply_changes_a_type_only_when_no_record_has_a_value(
    env: SimpleNamespace,
) -> None:
    tenant_id = await env.make_tenant("retype")
    report, stored = await _apply_grade(env, tenant_id, "data")
    assert (report.ok, stored) == (True, "data"), report.errors
    report, stored = await _apply_grade(env, tenant_id, "int")
    assert (report.ok, stored) == (True, "int"), report.errors

    await env.owner.execute(
        "INSERT INTO crm.customer (tenant_id, name, customer_name, custom)"
        " VALUES ($1, 'C-1', 'Graded', '{\"x_grade\": 5}')",
        tenant_id,
    )
    report, stored = await _apply_grade(env, tenant_id, "data")
    assert (report.ok, stored) == (False, "int")
    assert "1 record(s)" in report.errors[0]
    # Deleted and created again is no way around it, and the same type is an undo.
    report, stored = await _apply_grade(env, tenant_id, None)
    assert (report.ok, stored) == (True, None), report.errors
    report, stored = await _apply_grade(env, tenant_id, "data")
    assert (report.ok, stored) == (False, None)
    report, stored = await _apply_grade(env, tenant_id, "int")
    assert (report.ok, stored) == (True, "int"), report.errors


async def test_an_apply_keeps_the_age_of_a_field_unless_its_type_changes(
    env: SimpleNamespace,
) -> None:
    """An anonymization judges by it which values in the history are the field's own."""
    tenant_id = await env.make_tenant("age")
    await _apply_grade(env, tenant_id, "data")
    await env.owner.execute(
        "UPDATE meta.customization SET created_at = '2020-01-01' WHERE tenant_id = $1", tenant_id
    )
    year = (
        "SELECT extract(year FROM created_at)::int FROM meta.customization"
        " WHERE tenant_id = $1 AND payload ->> 'label' = $2"
    )
    desired = _grade("data")
    desired["kinds"]["customizations"][0]["payload"]["label"] = "Renamed"
    plan = await plan_for_apply(env.engine, tenant_id=tenant_id, desired=parse_desired(desired))
    report = await apply_plan(env.engine, tenant_id=tenant_id, plan=plan)
    assert report.ok, report.errors
    assert await env.owner.fetchval(year, tenant_id, "Renamed") == 2020
    report, stored = await _apply_grade(env, tenant_id, "int")
    assert (report.ok, stored) == (True, "int"), report.errors
    assert await env.owner.fetchval(year, tenant_id, "Grade") > 2020


async def test_an_apply_never_leaves_two_fields_of_one_name(env: SimpleNamespace) -> None:
    """Twice in the file: the last one counts. Added by somebody else meanwhile: refused."""
    tenant_id = await env.make_tenant("twice")
    fields = "SELECT count(*) FROM meta.customization WHERE tenant_id = $1"
    twice = _grade("data")
    twice["kinds"]["customizations"] += _grade("int")["kinds"]["customizations"]
    plan = await plan_for_apply(env.engine, tenant_id=tenant_id, desired=parse_desired(twice))
    report = await apply_plan(env.engine, tenant_id=tenant_id, plan=plan)
    assert report.ok, report.errors
    assert await env.owner.fetchval(fields, tenant_id) == 1

    tenant_id = await env.make_tenant("meanwhile")
    plan = await plan_for_apply(
        env.engine, tenant_id=tenant_id, desired=parse_desired(_grade("data"))
    )
    async with env.owner.transaction():
        await env.owner.execute(
            "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
            " VALUES ($1, 'crm.Customer', 'custom_field',"
            ' \'{"name": "x_grade", "type": "int", "label": "Grade"}\')',
            tenant_id,
        )
        applying = asyncio.create_task(apply_plan(env.engine, tenant_id=tenant_id, plan=plan))
        waits = (
            "SELECT EXISTS (SELECT 1 FROM pg_stat_activity"
            " WHERE pg_backend_pid() = ANY(pg_blocking_pids(pid)))"
        )
        while not applying.done() and not await env.owner.fetchval(waits):  # noqa: ASYNC110
            await asyncio.sleep(0.01)
    report = await applying
    assert not report.ok
    assert "'x_grade' already exists" in report.errors[0]
    assert await env.owner.fetchval(fields, tenant_id) == 1


async def test_an_apply_refuses_a_custom_field_on_a_ledger(env: SimpleNamespace) -> None:
    tenant_id = await env.make_tenant("ledger")
    desired = _grade("data")
    desired["kinds"]["customizations"][0]["target"] = "accounting.GLEntry"
    plan = await plan_for_apply(env.engine, tenant_id=tenant_id, desired=parse_desired(desired))
    report = await apply_plan(env.engine, tenant_id=tenant_id, plan=plan)
    assert not report.ok
    assert "is a ledger" in report.errors[0]


async def test_values_of_deleted_fields_are_no_settings(env: SimpleNamespace) -> None:
    """An export leaves them out, and an apply does not throw them away."""
    tenant_id = await env.make_tenant("gone")
    await env.owner.execute(
        "INSERT INTO cfg.settings (tenant_id, name, site_name, custom)"
        ' VALUES ($1, \'CFG\', \'Old\', \'{"x_gone": "kept", "x_live": "a"}\')',
        tenant_id,
    )
    await env.owner.execute(
        "INSERT INTO meta.deleted_custom_field (tenant_id, target, name, fieldtype)"
        " VALUES ($1, 'cfg.Settings', 'x_gone', 'data')",
        tenant_id,
    )
    await env.owner.execute(
        "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
        " VALUES ($1, 'cfg.Settings', 'custom_field',"
        ' \'{"name": "x_live", "type": "data", "label": "Live"}\')',
        tenant_id,
    )
    exported = await export_tenant(env.engine, tenant_id=tenant_id)
    values = next(
        item.data["values"]
        for item in exported.kinds["settings"]
        if item.data["entity"] == "cfg.Settings"
    )
    assert values["custom"] == {"x_live": "a"}

    item = {"entity": "cfg.Settings", "values": {"site_name": "New", "custom": {"x_live": "b"}}}
    desired = parse_desired({"format_version": 1, "kinds": {"settings": [item]}})
    plan = await plan_for_apply(env.engine, tenant_id=tenant_id, desired=desired)
    report = await apply_plan(env.engine, tenant_id=tenant_id, plan=plan)
    assert report.ok, report.errors
    stored = await env.owner.fetchrow(
        "SELECT site_name, custom::text AS custom FROM cfg.settings WHERE tenant_id = $1",
        tenant_id,
    )
    assert stored["site_name"] == "New"
    assert json.loads(stored["custom"]) == {"x_gone": "kept", "x_live": "b"}


@pytest.mark.parametrize("fieldtype", ["data", "int"])
async def test_a_file_that_does_not_say_personal_data_leaves_it_as_it_is(
    env: SimpleNamespace, fieldtype: str
) -> None:
    """Silent: on stays on, also for a field that is retyped or comes back. ``false`` holds."""
    tenant_id = await env.make_tenant("personal")

    async def apply(kind: str | None, **says: bool) -> Any:
        desired = _grade(kind)
        for item in desired["kinds"]["customizations"]:
            item["payload"].update(says)
        plan = await plan_for_apply(
            env.engine, tenant_id=tenant_id, desired=parse_desired(desired), prune=True
        )
        report = await apply_plan(env.engine, tenant_id=tenant_id, plan=plan, prune=True)
        assert report.ok, report.errors
        again = await plan_for_apply(
            env.engine, tenant_id=tenant_id, desired=parse_desired(desired), prune=True
        )
        assert not again.has_changes
        return await env.owner.fetchval(
            "SELECT (payload ->> 'personal_data')::boolean FROM meta.customization"
            " WHERE tenant_id = $1 AND kind = 'custom_field'",
            tenant_id,
        )

    assert await apply("data", personal_data=True) is True
    assert await apply("data") is True
    assert await apply(fieldtype) is True  # no record has a value yet
    await env.owner.execute(
        "INSERT INTO crm.customer (tenant_id, name, customer_name, custom)"
        " VALUES ($1, 'C-1', 'Graded', '{\"x_grade\": 5}')",
        tenant_id,
    )
    await apply(None)
    assert await apply(fieldtype) is True
    assert await apply(fieldtype, personal_data=False) is False
    assert await apply(fieldtype) is False
    await apply(None)
    assert not await apply(fieldtype)
    assert await apply(fieldtype, personal_data=True) is True
    await apply(None)
    assert await apply(fieldtype, personal_data=False) is False
