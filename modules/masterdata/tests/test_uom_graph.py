"""UOM graph resolution: chains, cycles, direction, categories.

Pure tests: no database needed. ``resolve_factor`` is the offline core of
``convert_uom`` — breadth-first over stored directions, staying inside
one category.
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from uuid import UUID

import pytest
from erp_masterdata.errors import (
    MissingConversionError,
    UnknownUomError,
    UomCategoryError,
)
from erp_masterdata.uom import resolve_factor

KG = UUID("11111111-1111-1111-1111-111111111111")
G = UUID("22222222-2222-2222-2222-222222222222")
T = UUID("33333333-3333-3333-3333-333333333333")
M = UUID("44444444-4444-4444-4444-444444444444")
L = UUID("55555555-5555-5555-5555-555555555555")
OZ = UUID("88888888-8888-8888-8888-888888888888")
DAY = UUID("66666666-6666-6666-6666-666666666666")
H = UUID("77777777-7777-7777-7777-777777777777")

GRAPH = {
    KG: ("Mass", ((G, Decimal("1000")),)),
    G: ("Mass", ()),
    T: ("Mass", ((KG, Decimal("1000")),)),
    M: ("Length", ()),
    L: ("Volume", ()),
    DAY: ("Time", ((H, Decimal("24")),)),
    H: ("Time", ()),
    OZ: ("Mass", ()),
}


def test_resolve_factor_direct_and_inverse() -> None:
    assert resolve_factor(GRAPH, from_uom=KG, to_uom=G) == Decimal("1000")
    assert resolve_factor(GRAPH, from_uom=G, to_uom=KG) == Decimal("0.001")


def test_resolve_factor_chains() -> None:
    assert resolve_factor(GRAPH, from_uom=T, to_uom=G) == Decimal("1000000")
    assert resolve_factor(GRAPH, from_uom=G, to_uom=T) == Decimal("0.000001")
    assert resolve_factor(GRAPH, from_uom=DAY, to_uom=H) == Decimal("24")


def test_resolve_factor_same_unit_is_one() -> None:
    assert resolve_factor(GRAPH, from_uom=KG, to_uom=KG) == Decimal("1")


def test_resolve_factor_rejects_cross_category() -> None:
    with pytest.raises(UomCategoryError):
        resolve_factor(GRAPH, from_uom=KG, to_uom=M)
    with pytest.raises(UomCategoryError):
        resolve_factor(GRAPH, from_uom=M, to_uom=L)


def test_resolve_factor_missing_path() -> None:
    with pytest.raises(MissingConversionError):
        resolve_factor(GRAPH, from_uom=G, to_uom=OZ)


def test_resolve_factor_unknown_unit() -> None:
    with pytest.raises(UnknownUomError):
        resolve_factor(GRAPH, from_uom=uuid.uuid4(), to_uom=KG)
    with pytest.raises(UnknownUomError):
        resolve_factor(GRAPH, from_uom=KG, to_uom=uuid.uuid4())


def test_resolve_factor_cycle_terminates() -> None:
    cyclic = {
        KG: ("Mass", ((G, Decimal("1000")),)),
        G: ("Mass", ((KG, Decimal("0.001")),)),
    }
    assert resolve_factor(cyclic, from_uom=KG, to_uom=G) == Decimal("1000")
    assert resolve_factor(cyclic, from_uom=G, to_uom=KG) == Decimal("0.001")
