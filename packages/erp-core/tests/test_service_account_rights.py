"""What the people behind a service account let it do (issue #412, ADR 0014).

The rules between scopes and people, without a database: the grants of the roles
are given, and the store answers for the account.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any
from uuid import UUID, uuid4

import pytest
from erp_core.permissions import (
    PermissionBundle,
    PermissionRow,
    PermissionStore,
    RecordRule,
    UserPermissionRow,
    can,
    user_permission_defaults,
)
from erp_core.service_accounts import SCOPE_ACTIONS, AccountAccess, Guarantor, Scope, _guarantors

TENANT = uuid4()
ORDER, QUOTE, LINE = "t.Order", "t.Quote", "t.Line"


class _NoProfiles:
    """A database in which nobody has a module profile."""

    async def fetch(self, _query: str, *_args: Any) -> list[Any]:
        return []


def _bundle(entity: str, *grants: tuple[str, int, Iterable[str]], **values: Any) -> Any:
    return PermissionBundle(
        entity_key=entity,
        permissions=tuple(
            PermissionRow(entity, role, level, frozenset(rights), if_owner=False)
            for role, level, rights in grants
        ),
        record_rules=values.pop("rules", ()),
        **values,
    )


async def _granted(
    entity: str, bundles: list[Any], scopes: list[Scope], *people: tuple[str, ...]
) -> Any:
    """The bundle an account with ``scopes`` gets, answered for by people with these roles."""
    account = AccountAccess(
        account_id=uuid4(),
        user_id=uuid4(),
        name="Shop",
        scopes=tuple(scopes),
        guarantors=tuple(Guarantor(uuid4(), roles) for roles in people),
    )
    store = PermissionStore(
        account=account,
        _role_bundles={(str(TENANT), bundle.entity_key): bundle for bundle in bundles},
    )
    connection: Any = _NoProfiles()
    return await store.for_entity(connection, tenant_id=TENANT, entity_key=entity)


def _rights(bundle: Any) -> dict[int, set[str]]:
    found: dict[int, set[str]] = {}
    for row in bundle.permissions:
        found.setdefault(row.permlevel, set()).update(row.rights)
    return found


def _scope(entity: str, *actions: str, levels: Iterable[int] = ()) -> Scope:
    return Scope(entity, frozenset({"read", *actions}), frozenset(levels))


async def test_a_right_to_change_fields_is_no_right_to_make_documents() -> None:
    """Writing at level 1 fills in fields; without create at level 0 nothing is made."""
    lost_create = _bundle(ORDER, ("Clerk", 0, {"read"}), ("Clerk", 1, {"read", "write"}))
    scope = _scope(ORDER, "create", "amend", levels=[1])
    assert _rights(await _granted(ORDER, [lost_create], [scope], ("Clerk",))) == {
        0: {"read"},
        1: {"read"},
    }

    holds = _bundle(ORDER, ("Clerk", 0, {"read", "write", "create"}), ("Clerk", 1, {"write"}))
    rights = _rights(await _granted(ORDER, [holds], [scope], ("Clerk",)))
    assert {"create", "amend"} <= rights[0]
    assert "create" in rights[1]


async def test_create_needs_write_from_the_person() -> None:
    """A role with create alone can't fill in a document, so neither can its account."""
    bundle = _bundle(ORDER, ("Clerk", 0, {"read", "create"}))
    rights = _rights(await _granted(ORDER, [bundle], [_scope(ORDER, "create")], ("Clerk",)))
    assert rights == {0: {"read"}}


async def test_rows_open_a_field_level_only_when_every_scope_does() -> None:
    """The same rows belong to two documents: one scope must not open the other's fields."""
    everything = {"read", "write", "create"}
    bundles = [
        _bundle(LINE, ("Clerk", 0, everything), ("Clerk", 1, everything), is_child=True,
                parents=(ORDER, QUOTE)),
        _bundle(ORDER, ("Clerk", 0, everything)),
        _bundle(QUOTE, ("Clerk", 0, everything)),
    ]  # fmt: skip
    order, quote = _scope(ORDER, "write", levels=[1]), _scope(QUOTE, "write")
    assert set(_rights(await _granted(LINE, bundles, [order], ("Clerk",)))) == {0, 1}
    assert set(_rights(await _granted(LINE, bundles, [order, quote], ("Clerk",)))) == {0}


async def test_record_rules_come_with_the_roles_of_each_person() -> None:
    by_role = {"field": "region", "op": "in", "value": "$user.roles"}
    other = {"field": "status", "op": "=", "value": "open"}
    bundle = _bundle(
        ORDER,
        ("Clerk", 0, {"read"}),
        ("North", 0, {"read"}),
        rules=(
            RecordRule(ORDER, roles=("Clerk",), apply_to=frozenset({"read"}), filter=by_role),
            RecordRule(ORDER, roles=("Visitor",), apply_to=frozenset({"read"}), filter=other),
        ),
    )
    got = await _granted(ORDER, [bundle], [_scope(ORDER)], ("Clerk", "North"), ("North",))
    # The roles are the person's: the account has none, so "$user.roles" would
    # be an empty list for it. The rule for a role nobody here has stays out.
    assert [(rule.roles, rule.filter) for rule in got.record_rules] == [
        ((), {"field": "region", "op": "in", "value": ["Clerk", "North"]})
    ]


async def test_one_unknown_person_leaves_nobody() -> None:
    """The other one alone never answers for an account that two people stand for."""
    connection: Any = _NoProfiles()
    for people in ((None, uuid4()), (uuid4(), None), (None, None)):
        assert await _guarantors(connection, tenant_id=TENANT, people=people) == ()


@pytest.mark.parametrize("first", [0, 1])
def test_a_default_must_fit_every_layer(first: int) -> None:
    """A record that one person can't see is not filled in for the account."""
    a, b = str(UUID(int=1)), str(UUID(int=2))
    rows = [
        UserPermissionRow("t.Customer", a, layer=first),
        UserPermissionRow("t.Customer", b, layer=first),
        UserPermissionRow("t.Customer", b, layer=1 - first),
    ]
    assert user_permission_defaults(rows) == {"t.Customer": b}


@pytest.mark.parametrize("action", SCOPE_ACTIONS)
def test_every_action_of_a_scope_can_be_asked_for(action: str) -> None:
    """``report`` too, although no role has it as a right (issue #524)."""
    bundle = _bundle(ORDER, ("scope", 0, {action}))
    for role, allowed in (("scope", True), ("other", False)):
        answer = can(bundle, roles=[role], user_id=str(uuid4()), entity_key=ORDER, right=action)
        assert answer is allowed
