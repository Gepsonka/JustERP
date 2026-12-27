"""Unit tests for the permission engine (issue #26, ``ARCHITECTURE.md`` §15).

Pure evaluation rules: role-union grants, ``if_owner``, default deny,
permlevel gating (with the permlevel-0 master switch), record-rule
variable resolution, and tighten-only tenant customization folding. No
database needed — the store layer is covered by the API database tests.
"""

from __future__ import annotations

import pytest
from erp_core.errors import ValidationError
from erp_core.permissions import (
    PermissionBundle,
    PermissionRow,
    RecordRule,
    TenantPermissionRule,
    TenantRecordRule,
    _parse_tenant_record_rule,
    apply_tenant_permission_rules,
    can,
    forbidden,
    granted_permlevels,
    readable_fields,
    record_filter,
    require_permission,
    resolve_user_variables,
    writable_fields,
)

ENTITY = "test.Widget"


def _row(role: str, *rights: str, permlevel: int = 0, if_owner: bool = False) -> PermissionRow:
    return PermissionRow(
        entity_key=ENTITY,
        role=role,
        permlevel=permlevel,
        rights=frozenset(rights),
        if_owner=if_owner,
    )


def _bundle(*rows: PermissionRow, rules: tuple[RecordRule, ...] = ()) -> PermissionBundle:
    return PermissionBundle(entity_key=ENTITY, permissions=rows, record_rules=rules)


# ---------------------------------------------------------------------------
# can(): union, if_owner, default deny
# ---------------------------------------------------------------------------


def test_union_of_roles_grants_when_any_role_matches() -> None:
    bundle = _bundle(_row("Sales User", "read"), _row("Support", "write"))
    assert can(
        bundle, roles=["Support", "Sales User"], user_id="u1", entity_key=ENTITY, right="read"
    )
    assert can(bundle, roles=["Support"], user_id="u1", entity_key=ENTITY, right="write")
    assert not can(bundle, roles=["Support"], user_id="u1", entity_key=ENTITY, right="read")


def test_default_deny_without_matching_grant() -> None:
    assert not can(_bundle(), roles=["Tenant Admin"], user_id="u1", entity_key=ENTITY, right="read")
    bundle = _bundle(_row("Sales User", "read"))
    assert not can(bundle, roles=["Tenant Admin"], user_id="u1", entity_key=ENTITY, right="read")
    assert not can(bundle, roles=["Sales User"], user_id="u1", entity_key=ENTITY, right="delete")
    assert not can(
        bundle, roles=["Sales User"], user_id="u1", entity_key="test.Order", right="read"
    )


def test_unknown_right_is_rejected() -> None:
    with pytest.raises(ValueError, match="unknown right"):
        can(_bundle(), roles=["Tenant Admin"], user_id="u1", entity_key=ENTITY, right="approve")


def test_if_owner_grant_applies_only_to_owned_rows() -> None:
    bundle = _bundle(_row("Sales User", "write", if_owner=True))
    assert can(
        bundle,
        roles=["Sales User"],
        user_id="u1",
        entity_key=ENTITY,
        right="write",
        doc={"owner_id": "u1"},
    )
    assert not can(
        bundle,
        roles=["Sales User"],
        user_id="u1",
        entity_key=ENTITY,
        right="write",
        doc={"owner_id": "u2"},
    )
    assert not can(
        bundle, roles=["Sales User"], user_id="u1", entity_key=ENTITY, right="write", doc={}
    )
    assert not can(
        bundle, roles=["Sales User"], user_id="u1", entity_key=ENTITY, right="write", doc=None
    )


def test_if_owner_is_ignored_on_create() -> None:
    bundle = _bundle(_row("Sales User", "create", if_owner=True))
    assert can(
        bundle,
        roles=["Sales User"],
        user_id="u1",
        entity_key=ENTITY,
        right="create",
        for_create=True,
    )


def test_plain_grant_beats_if_owner_restriction() -> None:
    bundle = _bundle(_row("Sales Manager", "write"), _row("Sales User", "write", if_owner=True))
    assert can(
        bundle,
        roles=["Sales Manager", "Sales User"],
        user_id="u9",
        entity_key=ENTITY,
        right="write",
        doc={"owner_id": "u1"},
    )


def test_forbidden_names_entity_and_right_only() -> None:
    error = forbidden(ENTITY, "delete")
    assert ENTITY in str(error)
    assert "delete" in str(error)
    assert "rule" not in str(error).lower()


# ---------------------------------------------------------------------------
# permlevels
# ---------------------------------------------------------------------------

FIELDS = [("customer_name", 0), ("email", 0), ("credit_limit", 1), ("ssn", 2)]


def test_permlevel_gating_needs_level_and_master_switch() -> None:
    bundle = _bundle(
        _row("Tenant Admin", "read", "write", permlevel=0),
        _row("Tenant Admin", "read", permlevel=1),
    )
    assert readable_fields(bundle, roles=["Tenant Admin"], entity_key=ENTITY, fields=FIELDS) == [
        "customer_name",
        "email",
        "credit_limit",
    ]
    assert writable_fields(bundle, roles=["Tenant Admin"], entity_key=ENTITY, fields=FIELDS) == [
        "customer_name",
        "email",
    ]


def test_no_level_zero_grant_hides_everything() -> None:
    bundle = _bundle(_row("Auditor", "read", permlevel=1))
    assert readable_fields(bundle, roles=["Auditor"], entity_key=ENTITY, fields=FIELDS) == []
    assert granted_permlevels(bundle, roles=["Auditor"], entity_key=ENTITY, right="read") == {1}


# ---------------------------------------------------------------------------
# record rules: variables, combining, if_owner
# ---------------------------------------------------------------------------


def test_resolve_user_variables_substitutes_exact_matches() -> None:
    node = {
        "and": [
            {"field": "owner_id", "op": "=", "value": "$user.id"},
            {"field": "tenant_id", "op": "=", "value": "$user.tenant_id"},
            {"field": "role", "op": "in", "value": "$user.roles"},
            {"field": "note", "op": "=", "value": "owner: $user.id"},
        ]
    }
    assert resolve_user_variables(node, user_id="u1", tenant_id="t1", roles=["Sales User"]) == {
        "and": [
            {"field": "owner_id", "op": "=", "value": "u1"},
            {"field": "tenant_id", "op": "=", "value": "t1"},
            {"field": "role", "op": "in", "value": ["Sales User"]},
            {"field": "note", "op": "=", "value": "owner: $user.id"},
        ]
    }


def test_resolve_unknown_user_variable_fails_closed() -> None:
    with pytest.raises(ValidationError, match="Unknown user variable"):
        resolve_user_variables(
            {"field": "owner_id", "op": "=", "value": "$user.email"},
            user_id="u1",
            tenant_id="t1",
            roles=[],
        )


def _rule(
    *roles: str,
    apply_to: tuple[str, ...] = ("read", "write"),
    entity: str = ENTITY,
    field: str | None = None,
    op: str = "=",
    value: object = "$user.id",
) -> RecordRule:
    if field is None:
        node: dict[str, object] = {"field": "owner_id", "op": "=", "value": "$user.id"}
    else:
        node = {"field": field, "op": op, "value": value}
    return RecordRule(entity_key=entity, roles=roles, apply_to=frozenset(apply_to), filter=node)


def test_record_filter_combines_module_rules_with_and() -> None:
    bundle = _bundle(
        _row("Sales User", "read"),
        rules=(
            _rule("Sales User"),
            _rule("Sales User", field="region", op="=", value="EMEA"),
        ),
    )
    node = record_filter(
        bundle, roles=["Sales User"], user_id="u1", tenant_id="t1", entity_key=ENTITY, right="read"
    )
    assert node == {
        "and": [
            {"field": "owner_id", "op": "=", "value": "u1"},
            {"field": "region", "op": "=", "value": "EMEA"},
        ]
    }


def test_record_filter_skips_other_roles_rights_and_entities() -> None:
    bundle = _bundle(
        _row("Sales User", "read"),
        rules=(
            _rule("Sales Manager"),
            _rule("Sales User", apply_to=("delete",)),
            _rule(entity="test.Order"),
        ),
    )
    assert (
        record_filter(
            bundle,
            roles=["Sales User"],
            user_id="u1",
            tenant_id="t1",
            entity_key=ENTITY,
            right="read",
        )
        is None
    )


def test_record_filter_ignores_non_row_rights() -> None:
    bundle = _bundle(_row("Tenant Admin", "export"))
    assert (
        record_filter(
            bundle,
            roles=["Tenant Admin"],
            user_id="u1",
            tenant_id="t1",
            entity_key=ENTITY,
            right="export",
        )
        is None
    )


def test_if_owner_only_grant_adds_owner_clause() -> None:
    bundle = _bundle(_row("Sales User", "read", if_owner=True))
    assert record_filter(
        bundle, roles=["Sales User"], user_id="u1", tenant_id="t1", entity_key=ENTITY, right="read"
    ) == {"field": "owner_id", "op": "=", "value": "u1"}


def test_plain_grant_adds_no_owner_clause() -> None:
    bundle = _bundle(_row("Tenant Admin", "read"))
    assert (
        record_filter(
            bundle,
            roles=["Tenant Admin"],
            user_id="u1",
            tenant_id="t1",
            entity_key=ENTITY,
            right="read",
        )
        is None
    )


# ---------------------------------------------------------------------------
# tighten-only tenant rules
# ---------------------------------------------------------------------------


def test_tenant_rule_intersects_module_grant() -> None:
    module = [_row("Sales User", "read", "write", "create")]
    tenant = [
        TenantPermissionRule(
            entity_key=ENTITY,
            role="Sales User",
            permlevel=0,
            rights=frozenset({"read"}),
            if_owner=False,
        )
    ]
    effective = apply_tenant_permission_rules(module, tenant)
    assert len(effective) == 1
    assert effective[0].rights == frozenset({"read"})
    bundle = PermissionBundle(entity_key=ENTITY, permissions=tuple(effective))
    assert can(bundle, roles=["Sales User"], user_id="u1", entity_key=ENTITY, right="read")
    assert not can(bundle, roles=["Sales User"], user_id="u1", entity_key=ENTITY, right="write")


def test_tenant_rule_cannot_exceed_module_grant() -> None:
    module = [_row("Sales User", "read")]
    tenant = [
        TenantPermissionRule(
            entity_key=ENTITY,
            role="Sales User",
            permlevel=0,
            rights=frozenset({"read", "write", "delete"}),
            if_owner=False,
        )
    ]
    assert apply_tenant_permission_rules(module, tenant)[0].rights == frozenset({"read"})


def test_tenant_rule_without_module_grant_adds_nothing() -> None:
    module = [_row("Sales User", "read")]
    tenant = [
        TenantPermissionRule(
            entity_key=ENTITY,
            role="Stranger",
            permlevel=0,
            rights=frozenset({"read"}),
            if_owner=False,
        )
    ]
    assert apply_tenant_permission_rules(module, tenant) == module


def test_tenant_rules_apply_per_key_and_stack() -> None:
    module = [
        _row("Sales User", "read", "write"),
        _row("Sales User", "read", permlevel=1),
    ]
    tenant = [
        TenantPermissionRule(
            entity_key=ENTITY,
            role="Sales User",
            permlevel=0,
            rights=frozenset({"read"}),
            if_owner=False,
        ),
        TenantPermissionRule(
            entity_key=ENTITY,
            role="Sales User",
            permlevel=0,
            rights=frozenset({"write"}),
            if_owner=False,
        ),
    ]
    effective = apply_tenant_permission_rules(module, tenant)
    by_level = {row.permlevel: row.rights for row in effective}
    assert by_level[0] == frozenset()
    assert by_level[1] == frozenset({"read"})


def test_require_permission_rejects_unknown_right() -> None:
    with pytest.raises(ValueError, match="unknown right"):
        require_permission(ENTITY, "approve")


def test_a_tenant_record_rule_takes_only_rights_that_rules_filter() -> None:
    """The others would be stored and never applied (issue #512)."""
    rule = {"entity": ENTITY, "roles": ["Sales User"], "filter": {"region": {"eq": "EMEA"}}}
    parsed = _parse_tenant_record_rule({**rule, "apply_to": ["read"]}, source="test")
    assert parsed.apply_to == {"read"}
    for refused in (["export"], ["read", "export"], [], "read"):
        with pytest.raises(ValidationError, match="apply_to"):
            _parse_tenant_record_rule({**rule, "apply_to": refused}, source="test")


def test_tenant_record_rule_validation() -> None:
    bundle = _bundle(_row("Sales User", "read"))
    tenant_rules = (
        TenantRecordRule(
            entity_key=ENTITY,
            roles=("Sales User",),
            apply_to=frozenset({"read"}),
            filter={"field": "region", "op": "=", "value": "EMEA"},
        ),
    )
    combined = PermissionBundle(
        entity_key=ENTITY,
        permissions=bundle.permissions,
        record_rules=tuple(
            RecordRule(entity_key=r.entity_key, roles=r.roles, apply_to=r.apply_to, filter=r.filter)
            for r in tenant_rules
        ),
    )
    assert record_filter(
        combined,
        roles=["Sales User"],
        user_id="u1",
        tenant_id="t1",
        entity_key=ENTITY,
        right="read",
    ) == {"field": "region", "op": "=", "value": "EMEA"}
