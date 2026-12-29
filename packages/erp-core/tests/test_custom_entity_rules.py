"""What an entity made in the app can be and become, without a database (ADR 0016)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from erp_core.custom_entities.limits import DefinitionLimits
from erp_core.custom_entities.option_rules import (
    ENTITY_RULES,
    FIELD_RULES,
    REFUSED,
    REFUSED_IN_FIELDS,
    Access,
    changed_options,
    decided_options,
    rule_of,
)
from erp_core.custom_entities.rules import completed
from erp_core.data.tenant_sql import entity_column
from erp_core.definitions.entity import EntityDefinition
from erp_core.kernel.schema.records import PARTITIONS, SHARED_TABLES
from erp_core.kernel.sync import load_kernel_metadata
from erp_core.metadata.sync import load_module_metadata
from erp_core.naming import can_share_counter, parse_series

REPO_ROOT = Path(__file__).resolve().parents[3]
_SCHEMA: dict[str, Any] = EntityDefinition.json_schema()


def _resolved(node: dict[str, Any]) -> dict[str, Any]:
    while "$ref" in node:
        node = _SCHEMA["$defs"][node["$ref"].rpartition("/")[2]]
    return node


def _field_options() -> Iterator[str]:
    """Every option that any field type has, nested ones as ``options.x``."""
    items = _SCHEMA["properties"]["fields"]["items"]
    for reference in items["discriminator"]["mapping"].values():
        for name, option in _resolved({"$ref": reference})["properties"].items():
            if name == "options":
                yield from (f"options.{key}" for key in _resolved(option)["properties"])
            else:
                yield name


# ---------------------------------------------------------------------------
# Every option is thought about
# ---------------------------------------------------------------------------
def test_every_option_of_an_entity_says_who_may_change_it() -> None:
    options = set(_SCHEMA["properties"]) - {"fields"}
    assert options == ENTITY_RULES.keys() | REFUSED.keys()
    assert not ENTITY_RULES.keys() & REFUSED.keys()


def test_every_option_of_a_field_says_who_may_change_it() -> None:
    options = set(_field_options()) - {"name"}
    assert options == FIELD_RULES.keys() | REFUSED_IN_FIELDS.keys()
    assert not FIELD_RULES.keys() & REFUSED_IN_FIELDS.keys()


def test_an_option_that_is_off_is_as_if_it_was_left_out() -> None:
    before = {"unique": False, "permlevel": 0, "options": {"help": "a"}, "fields": []}
    after = {"required": True, "options": {}, "fields": [1]}
    assert changed_options(before, after) == {
        "options.help": ("a", None),
        "required": (None, True),
    }


@pytest.mark.parametrize("rules", [ENTITY_RULES, FIELD_RULES])
def test_an_option_that_nobody_listed_has_the_strictest_rule(rules: Any) -> None:
    rule = rule_of(rules, "brand_new")
    assert rule.access is Access.DECIDES
    assert not rule.fits(None, "a")
    assert not rule.fits("a", None)


def test_options_that_decide_who_sees_what_count_only_when_they_are_set() -> None:
    field = {"name": "a", "type": "link", "label": "A", "required": True, "permlevel": 0}
    assert decided_options({**field, "ignore_user_permissions": False}) == []
    assert decided_options({**field, "ignore_user_permissions": True, "permlevel": 2}) == [
        "permlevel",
        "ignore_user_permissions",
    ]


# ---------------------------------------------------------------------------
# Numbers
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("one", "other", "expected"),
    [
        ("INV-.####", "INV-.##", True),
        ("INV-.####", "IN-.####", False),
        ("INV-.YYYY.-.####", "INV-2026-.####", True),
        ("INV-.YYYY.-.####", "INV-26-.####", False),
        ("INV-.YYYY.-.####", "INV-.YY.MM.-.####", True),
        ("INV-.YYYY.-.####", "INV-ABCD-.####", False),
        ("{kind}-.####", "CAR-.####", True),
        ("{kind}-.####", "CAR_.####", False),
        ("A-{kind}-.####", "B-{kind}-.####", False),
        ("A{one}B.####", "{two}CB.####", True),
    ],
)
def test_two_series_that_can_have_the_same_counter(one: str, other: str, expected: bool) -> None:
    assert can_share_counter(parse_series(one), parse_series(other)) is expected
    assert can_share_counter(parse_series(other), parse_series(one)) is expected


def test_the_series_an_entity_gets_can_never_meet_a_shipped_one() -> None:
    series = completed({"entity": "Vehicle", "label": "Vehicle", "fields": []})["naming"]["series"]
    assert series == "VEHICLE_.#####"
    any_default = parse_series("{name}_.#####")
    modules = [path.name for path in (REPO_ROOT / "modules").iterdir() if path.is_dir()]
    loaded = [load_module_metadata(module, REPO_ROOT) for module in sorted(modules)]
    entities = [row for metadata in (load_kernel_metadata(), *loaded) for row in metadata.entities]
    shipped = {
        row.key: str(json.loads(row.naming_rule)["series"]) for row in entities if row.naming_rule
    }
    assert len(shipped) > 20
    assert not [
        key for key, text in shipped.items() if can_share_counter(parse_series(text), any_default)
    ]


# ---------------------------------------------------------------------------
# Limits
# ---------------------------------------------------------------------------
def test_operators_change_the_limits() -> None:
    assert DefinitionLimits.from_env({}) == DefinitionLimits()
    env = {
        "CUSTOM_ENTITY_MAX_COUNT": "3",
        "CUSTOM_ENTITY_MAX_CHARACTERS": "-1",
        "CUSTOM_ENTITY_MAX_CHOICES": "many",
    }
    assert DefinitionLimits.from_env(env) == DefinitionLimits(entities=3)


# ---------------------------------------------------------------------------
# The shared tables
# ---------------------------------------------------------------------------
def test_the_guard_knows_every_partition() -> None:
    assert PARTITIONS == 32
    for table in SHARED_TABLES:
        names = [table, *(f"{table}_p{number:02}" for number in range(PARTITIONS))]
        names += [name.partition(".")[2] for name in names]
        assert {entity_column(name) for name in names} == {"entity_id"}
    assert entity_column("sales.record") is None
