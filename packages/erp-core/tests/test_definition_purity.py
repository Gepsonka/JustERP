"""A definition file only describes (ADR 0015): what the loader refuses to run."""

from __future__ import annotations

import ast

import pytest
from erp_core.definitions.purity import impurities

IMPORT = "from erp_core.definitions import Data, Entity, Index, Select, column, expression\n"


def _in_class(line: str) -> str:
    return f"{IMPORT}class A(Entity):\n    {line}\n"


def _messages(source: str) -> list[str]:
    return [f"{line}: {message}" for line, message in impurities(ast.parse(source))]


@pytest.mark.parametrize(
    "source",
    [
        _in_class('"""Text."""'),
        _in_class('a = Data(label="A" + "B", width=-1)'),
        _in_class("a = column.Data()"),
        _in_class('a = Data()\n    indexes = [Index(f"ix_{name}", name) for name in ["a", "b"]]'),
        f'{IMPORT}KINDS = ("x", "y")\nclass A(Entity):\n    a = Select(*KINDS)\n',
        'from __future__ import annotations\nCHECKS = {f"ck_{n}": f"{n} > 0" for n in ["a"]}\n',
        "from .customer import KINDS\nCOPY = [*KINDS]\n",
    ],
)
def test_descriptions_pass(source: str) -> None:
    assert _messages(source) == []


@pytest.mark.parametrize(
    ("source", "message"),
    [
        ("import os\n", "1: a definition only describes, 'import'"),
        ("from os import environ\n", "1: a definition may import erp_core.definitions"),
        ("from erp_core.definitions.loader import load_definitions\n", "not 'erp_core.def"),
        ("from erp_core.definitions import *\n", "import each name"),
        ("from erp_core.definitions import source\n", "has no 'source'"),
        ("from erp_core.definitions import entity\n", "has no 'entity'"),
        ("from ..api import router\n", "not '..api'"),
        ("from . import api\n", "not '.'"),
        ("if True:\n    A = 1\n", "a condition"),
        ("for a in []:\n    pass\n", "a loop statement"),
        ("def f():\n    pass\n", "a function"),
        ("A = lambda: 1\n", "Lambda"),
        ("A = 1 if 2 else 3\n", "IfExp"),
        ("A = [a for a in [1] if a]\n", "a condition"),
        ("A = {1, 2}\n", "Set"),
        ("A = open('x')\n", "only definition classes may be called"),
        ("A = open\n", "'open' is a builtin"),
        ("A = __file__\n", "is not known"),
        ("A = ''.__class__\n", "is private"),
        ("A = 'a'.join(['b'])\n", "only definition classes may be called"),
        ("A = {'a': 1, 'a': 2}\n", "'a' is there twice"),
        ("A = (b := 1)\n", "NamedExpr"),
        ("print(1)\n", "Expr is not possible"),
        (_in_class("a = Data()\n    a = Data()"), "'a' is assigned twice"),
        (_in_class("_lab = Data()"), "'_lab': a name in a class cannot start with '_'"),
        (_in_class("__module__ = 'q'"), "'__module__': a name in a class"),
        (_in_class("a: str = 'x'"), "an annotation"),
        ("__name__ = 'q'\n", "'__name__' belongs to Python"),
        ("from .b import __name__\n", "'__name__' is private"),
        ("from .b import __name__ as name\n", "'__name__' is private"),
        (f"{IMPORT}class A:\n    a = Data()\n", "has one base class: Entity, Table,"),
        (f"{IMPORT}class A(Data):\n    pass\n", "has one base class"),
        (f"{IMPORT}class A(Entity):\n    pass\nA = 'x'\n", "4: 'A' is assigned twice"),
        (f"{IMPORT}class Data(Entity):\n    pass\n", "'Data' is assigned twice"),
        ("A = (a for a in [1])\n", "GeneratorExp"),
        (
            f"{IMPORT}P = Data()\nA = f'{{P.origin}}'\n",
            "only 'column' and entities have attributes, not P",
        ),
        (_in_class("def f(self): ..."), "a function"),
        (_in_class("a = column.__loader__('x')"), "only definition classes"),
        (f"{IMPORT}@Data\nclass A(Entity):\n    pass\n", "a base class and nothing else"),
        (f"{IMPORT}class A(Entity, metaclass=Data):\n    pass\n", "a base class and nothing"),
        ("class A:\n    pass\nclass B(A):\n    pass\n", "3: a definition class has one base class"),
    ],
)
def test_everything_else_is_refused(source: str, message: str) -> None:
    assert any(message in found for found in _messages(source)), _messages(source)
