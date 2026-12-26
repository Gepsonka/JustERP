"""The model of the access rules, checked without a database (issue #415).

``test_access_table.py`` and ``test_access_sharing.py`` compare the engine with
this model, so it has to say what ``internal/api/access.md`` says: here are the
rows of its tables, and what must hold in every combination.
"""

from __future__ import annotations

import itertools
from dataclasses import replace

import pytest
from access_world import (
    CARRIED,
    GAPS,
    GRANTS,
    ON_OFF,
    RULES,
    SHARES,
    Caller,
    Grant,
    Share,
    Traits,
    acts,
    gives,
    holds,
    reads,
)

DOCUMENTS = [Traits(*parts) for parts in itertools.product(ON_OFF, ON_OFF, ON_OFF, SHARES)]
CALLERS = [Caller(*parts) for parts in itertools.product(GRANTS, GRANTS, RULES, ON_OFF)]
RIGHTS = ("write", "submit", "share", "delete")


def _seen(grant: Grant, *, narrowed: bool, shared: bool) -> set[str]:
    """Which kinds of document a caller reads, in the words of the docs."""
    who = Caller(grant, "none", "read" if narrowed else "no", narrowed)
    kinds = {
        "own, matching": Traits(mine=True, rule_ok=True, permitted=True, share="no"),
        "own": Traits(mine=True, rule_ok=False, permitted=False, share="no"),
        "matching": Traits(mine=False, rule_ok=True, permitted=True, share="no"),
        "any": Traits(mine=False, rule_ok=False, permitted=False, share="no"),
    }
    if shared:
        kinds["shared"] = Traits(mine=False, rule_ok=False, permitted=False, share="read")
    return {name for name, doc in kinds.items() if reads(doc, who)}


@pytest.mark.parametrize(
    ("grant", "shared", "free", "narrowed"),
    [
        ("none", False, set(), set()),
        ("none", True, {"shared"}, {"shared"}),
        (
            "all",
            False,
            {"own, matching", "own", "matching", "any"},
            {"own, matching", "matching"},
        ),
        (
            "all",
            True,
            {"own, matching", "own", "matching", "any", "shared"},
            {"own, matching", "matching", "shared"},
        ),
        ("own", False, {"own, matching", "own"}, {"own, matching"}),
        ("own", True, {"own, matching", "own", "shared"}, {"own, matching", "shared"}),
    ],
)
def test_reading_follows_the_table(
    grant: Grant, shared: bool, free: set[str], narrowed: set[str]
) -> None:
    assert _seen(grant, narrowed=False, shared=shared) == free
    assert _seen(grant, narrowed=True, shared=shared) == narrowed


@pytest.mark.parametrize(
    ("doc", "who", "allowed"),
    [
        # Seen through the role: a role grants the right, and rules for write match.
        (Traits(False, False, False, "no"), Caller("all", "all"), {"write", "submit", "delete"}),
        (Traits(False, False, False, "no"), Caller("all", "all", "write"), {"submit", "delete"}),
        (Traits(False, False, False, "no"), Caller("all", "none"), set()),
        # Through a share only: what the share carries.
        (Traits(False, False, False, "read"), Caller("all", "all", "read"), set()),
        (Traits(False, False, False, "full"), Caller("none", "none"), {"write", "submit"}),
        (Traits(False, False, False, "full"), Caller("none", "all"), {"write", "submit"}),
        # Both: either of the two.
        (Traits(False, True, True, "read"), Caller("all", "all"), {"write", "submit", "delete"}),
    ],
)
def test_changing_follows_the_table(doc: Traits, who: Caller, allowed: set[str]) -> None:
    assert {right for right in ("write", "submit", "delete") if acts(doc, who, right)} == allowed


def test_a_share_never_takes_anything_away() -> None:
    for doc, who in itertools.product(DOCUMENTS, CALLERS):
        alone = replace(doc, share="no")
        assert reads(doc, who) >= reads(alone, who)
        for right in RIGHTS:
            assert acts(doc, who, right) >= acts(alone, who, right)


def test_rules_and_user_permissions_never_open_anything() -> None:
    for doc, who in itertools.product(DOCUMENTS, CALLERS):
        free = replace(who, rule="no", permission=False)
        assert reads(doc, who) <= reads(doc, free)
        for right in RIGHTS:
            assert acts(doc, who, right) <= acts(doc, free, right)


def test_nobody_changes_or_gives_away_what_they_cannot_read() -> None:
    for doc, who in itertools.product(DOCUMENTS, CALLERS):
        for right in RIGHTS:
            assert holds(doc, who, right) <= acts(doc, who, right) <= reads(doc, who)
        for right in ("read", "write", "submit", "share"):
            assert gives(doc, who, right) <= holds(doc, who, "share")


def test_a_share_with_a_right_can_be_passed_on_with_it() -> None:
    """Whatever the role lacks; and with no more than that where the role gives nothing."""
    shares: tuple[Share, ...] = ("pass", "full")
    for share, gap in itertools.product(shares, GAPS):
        doc = Traits(mine=False, rule_ok=False, permitted=False, share=share)
        by_share = {"read", *CARRIED[share]}
        guest = Caller("none", "none")
        assert {right for right in ("read", *RIGHTS) if gives(doc, guest, right)} == by_share
        lacking = Caller("all", "all", gap=gap)
        assert all(gives(doc, lacking, right) for right in by_share)
