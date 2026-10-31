"""User Permissions: link-value restriction compilation (issue #92).

Pure unit tests for :func:`user_permission_filter` and
:func:`user_permission_defaults` — the read-path clause builder and the
create-path default picker. Database behaviour (RLS isolation, engine
enforcement end to end) is covered by ``supabase/tests/022`` and
``apps/api/tests/test_user_permissions.py``.
"""

from __future__ import annotations

from erp_core.permissions import (
    UserPermissionRow,
    user_permission_defaults,
    user_permission_filter,
)

ORG = "t99.UPOrg"
DOC = "t99.UPDoc"
OTHER = "t99.UPOther"

A = "11111111-1111-1111-1111-111111111111"
B = "22222222-2222-2222-2222-222222222222"


def _row(value: str, **kwargs: object) -> UserPermissionRow:
    return UserPermissionRow(entity_key=ORG, value=value, **kwargs)  # type: ignore[arg-type]


def test_no_rows_means_unrestricted() -> None:
    node = user_permission_filter(
        [], entity_key=DOC, link_fields=[("org", ORG, False)], right="read"
    )
    assert node is None


def test_apply_to_all_restricts_every_linking_entity() -> None:
    node = user_permission_filter(
        [_row(A)],
        entity_key=DOC,
        link_fields=[("org", ORG, False)],
        right="read",
    )
    assert node == {"field": "org", "op": "in", "value": [A]}


def test_scoped_row_applies_only_to_listed_entities() -> None:
    rows = [UserPermissionRow(entity_key=ORG, value=A, apply_to_all=False, entities=(DOC,))]
    assert user_permission_filter(
        rows, entity_key=DOC, link_fields=[("org", ORG, False)], right="read"
    ) == {"field": "org", "op": "in", "value": [A]}
    assert (
        user_permission_filter(
            rows, entity_key=OTHER, link_fields=[("org", ORG, False)], right="read"
        )
        is None
    )


def test_ignored_link_field_is_skipped() -> None:
    node = user_permission_filter(
        [_row(A)],
        entity_key=DOC,
        link_fields=[("org", ORG, True)],
        right="read",
    )
    assert node is None


def test_unrelated_restriction_leaves_entity_unrestricted() -> None:
    rows = [UserPermissionRow(entity_key="t99.UPRegion", value=A)]
    assert (
        user_permission_filter(
            rows, entity_key=DOC, link_fields=[("org", ORG, False)], right="read"
        )
        is None
    )


def test_multiple_values_and_fields_and() -> None:
    node = user_permission_filter(
        [_row(B), _row(A)],
        entity_key=DOC,
        link_fields=[("org", ORG, False), ("org2", ORG, False)],
        right="write",
    )
    assert node == {
        "and": [
            {"field": "org", "op": "in", "value": [A, B]},
            {"field": "org2", "op": "in", "value": [A, B]},
        ]
    }


def test_non_row_rights_do_not_compile() -> None:
    rows = [_row(A)]
    for right in ("create", "delete", "submit", "share", "export"):
        assert (
            user_permission_filter(
                rows, entity_key=DOC, link_fields=[("org", ORG, False)], right=right
            )
            is None
        )


def test_restricted_entity_filters_itself_by_id() -> None:
    node = user_permission_filter(
        [_row(A)],
        entity_key=ORG,
        link_fields=[],
        right="read",
    )
    assert node == {"field": "id", "op": "in", "value": [A]}


def test_self_filter_combines_with_link_clauses() -> None:
    rows = [
        _row(A),
        UserPermissionRow(entity_key=DOC, value=B),
    ]
    node = user_permission_filter(
        rows, entity_key=DOC, link_fields=[("org", ORG, False)], right="read"
    )
    assert node == {
        "and": [
            {"field": "org", "op": "in", "value": [A]},
            {"field": "id", "op": "in", "value": [B]},
        ]
    }


def test_scoped_row_does_not_self_filter_unlisted_entity() -> None:
    rows = [UserPermissionRow(entity_key=ORG, value=A, apply_to_all=False, entities=(DOC,))]
    assert (
        user_permission_filter(rows, entity_key=ORG, link_fields=[], right="read") is None
    )


def test_defaults_prefer_is_default_then_first() -> None:
    rows = [
        UserPermissionRow(entity_key=ORG, value=B),
        UserPermissionRow(entity_key=ORG, value=A, is_default=True),
    ]
    assert user_permission_defaults(rows) == {ORG: A}
    assert user_permission_defaults([_row(B), _row(A)]) == {ORG: B}
    assert user_permission_defaults([]) == {}


def test_defaults_cover_each_restricted_entity() -> None:
    rows = [_row(A), UserPermissionRow(entity_key="t99.UPRegion", value=B, is_default=True)]
    assert user_permission_defaults(rows) == {ORG: A, "t99.UPRegion": B}
