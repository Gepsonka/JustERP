"""Unit tests for the OpenAPI breaking-change classifier (issue #104, slice 1).

Pure stdlib: build minimal base/head documents in memory and assert the
classification from :mod:`tools.ci.openapi_diff`. The CLI exit-code contract
(``--require-version-bump-on-breaking``) is pinned through ``main()`` with
temporary files.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

TOOLS_DIR = Path(__file__).resolve().parents[1]


def _load_diff_tool() -> ModuleType:
    path = TOOLS_DIR / "openapi_diff.py"
    spec = importlib.util.spec_from_file_location("openapi_diff", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["openapi_diff"] = module
    spec.loader.exec_module(module)
    return module


diff_tool = _load_diff_tool()


def _doc(
    paths: dict[str, object] | None = None,
    schemas: dict[str, object] | None = None,
    version: str = "1.0",
) -> dict[str, object]:
    return {
        "openapi": "3.1.0",
        "info": {"title": "JustERP API", "version": version},
        "paths": paths or {},
        "components": {"schemas": schemas or {}},
    }


def _op(
    parameters: list[dict[str, object]] | None = None,
    responses: dict[str, object] | None = None,
    required_body: bool = False,
) -> dict[str, object]:
    operation: dict[str, object] = {
        "responses": responses or {"200": {"description": "ok"}},
    }
    if parameters is not None:
        operation["parameters"] = parameters
    if required_body:
        operation["requestBody"] = {"required": True, "content": {}}
    return operation


def _param(name: str, *, required: bool = False) -> dict[str, object]:
    return {"name": name, "in": "query", "required": required, "schema": {"type": "string"}}


# ---------------------------------------------------------------------------
# Paths and operations
# ---------------------------------------------------------------------------


def test_identical_documents_have_no_changes() -> None:
    base = _doc(paths={"/a": {"get": _op()}}, schemas={"W": {"type": "object"}})
    result = diff_tool.diff_documents(base, base)
    assert result.breaking == []
    assert result.non_breaking == []
    assert result.version_increased is False


def test_removed_path_and_method_are_breaking() -> None:
    base = _doc(paths={"/a": {"get": _op(), "post": _op()}, "/gone": {"get": _op()}})
    head = _doc(paths={"/a": {"get": _op()}})
    result = diff_tool.diff_documents(base, head)
    kinds = {c.kind for c in result.breaking}
    assert "path_removed" in kinds
    assert "method_removed" in kinds


def test_added_path_and_method_are_not_breaking() -> None:
    base = _doc(paths={"/a": {"get": _op()}})
    head = _doc(paths={"/a": {"get": _op(), "post": _op()}, "/b": {"get": _op()}})
    result = diff_tool.diff_documents(base, head)
    assert result.breaking == []
    assert {c.kind for c in result.non_breaking} == {"method_added", "path_added"}


def test_removed_response_status_is_breaking_added_is_not() -> None:
    base = _doc(paths={"/a": {"get": _op(responses={"200": {}, "404": {}})}})
    head = _doc(paths={"/a": {"get": _op(responses={"200": {}, "429": {}})}})
    result = diff_tool.diff_documents(base, head)
    assert [c.kind for c in result.breaking] == ["response_removed"]
    assert [c.kind for c in result.non_breaking] == ["response_added"]


def test_new_required_parameter_is_breaking_optional_is_not() -> None:
    base = _doc(paths={"/a": {"get": _op(parameters=[_param("q")])}})
    head = _doc(
        paths={
            "/a": {
                "get": _op(parameters=[_param("q"), _param("must", required=True), _param("nice")])
            }
        }
    )
    result = diff_tool.diff_documents(base, head)
    assert [c.kind for c in result.breaking] == ["required_parameter_added"]
    assert [c.kind for c in result.non_breaking] == ["parameter_added"]


def test_removed_parameter_and_newly_required_are_breaking() -> None:
    base = _doc(paths={"/a": {"get": _op(parameters=[_param("old"), _param("q")])}})
    head = _doc(paths={"/a": {"get": _op(parameters=[_param("q", required=True)])}})
    result = diff_tool.diff_documents(base, head)
    assert {c.kind for c in result.breaking} == {"parameter_removed", "parameter_became_required"}


def test_request_body_becoming_required_is_breaking() -> None:
    base = _doc(paths={"/a": {"post": _op()}})
    head = _doc(paths={"/a": {"post": _op(required_body=True)}})
    result = diff_tool.diff_documents(base, head)
    assert [c.kind for c in result.breaking] == ["request_body_became_required"]


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


def _schema(
    properties: dict[str, object],
    required: list[str] | None = None,
) -> dict[str, object]:
    return {"type": "object", "properties": properties, "required": required or []}


def test_removed_schema_and_field_are_breaking() -> None:
    base = _doc(
        schemas={
            "Gone": _schema({"a": {"type": "string"}}),
            "Keep": _schema({"a": {"type": "string"}, "b": {"type": "string"}}),
        }
    )
    head = _doc(schemas={"Keep": _schema({"a": {"type": "string"}})})
    result = diff_tool.diff_documents(base, head)
    assert {c.kind for c in result.breaking} == {"schema_removed", "field_removed"}


def test_field_becoming_required_is_breaking_optional_is_not() -> None:
    base = _doc(schemas={"W": _schema({"a": {"type": "string"}})})
    head = _doc(schemas={"W": _schema({"a": {"type": "string"}}, required=["a"])})
    result = diff_tool.diff_documents(base, head)
    assert [c.kind for c in result.breaking] == ["field_became_required"]
    relaxed = diff_tool.diff_documents(head, base)
    assert relaxed.breaking == []
    assert [c.kind for c in result.non_breaking or relaxed.non_breaking]


def test_new_required_field_is_breaking_optional_is_not() -> None:
    base = _doc(schemas={"W": _schema({})})
    head = _doc(
        schemas={
            "W": _schema(
                {"must": {"type": "string"}, "nice": {"type": "string"}}, required=["must"]
            )
        }
    )
    result = diff_tool.diff_documents(base, head)
    assert [c.kind for c in result.breaking] == ["field_became_required"]
    assert [c.kind for c in result.non_breaking] == ["field_added"]


def test_type_change_is_breaking_description_change_is_silent() -> None:
    base = _doc(schemas={"W": _schema({"a": {"type": "string", "description": "old"}})})
    changed = _doc(schemas={"W": _schema({"a": {"type": "integer", "description": "old"}})})
    result = diff_tool.diff_documents(base, changed)
    assert [c.kind for c in result.breaking] == ["type_changed"]
    cosmetic = _doc(schemas={"W": _schema({"a": {"type": "string", "description": "new"}})})
    quiet = diff_tool.diff_documents(base, cosmetic)
    assert quiet.breaking == []
    assert quiet.non_breaking == []


def test_removed_enum_value_is_breaking_added_is_not() -> None:
    base = _doc(schemas={"W": _schema({"a": {"type": "string", "enum": ["x", "y"]}})})
    head = _doc(schemas={"W": _schema({"a": {"type": "string", "enum": ["y", "z"]}})})
    result = diff_tool.diff_documents(base, head)
    assert [c.kind for c in result.breaking] == ["enum_value_removed"]
    assert [c.kind for c in result.non_breaking] == ["enum_value_added"]


# ---------------------------------------------------------------------------
# Versions and the CLI gate
# ---------------------------------------------------------------------------


def test_version_increase_detection() -> None:
    assert diff_tool._versions_increased("1.0", "1.1") is True
    assert diff_tool._versions_increased("1.9", "2.0") is True
    assert diff_tool._versions_increased("1.0", "1.0") is False
    assert diff_tool._versions_increased("2.0", "1.9") is False


def _write(tmp_path: Path, name: str, doc: dict[str, object]) -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(doc))
    return path


def test_cli_gate_requires_version_bump_on_breaking(tmp_path: Path) -> None:
    base = _doc(paths={"/a": {"get": _op()}})
    breaking = _doc(paths={})
    same = _doc(paths={"/a": {"get": _op()}})
    bumped = _doc(paths={}, version="1.1")
    base_file = _write(tmp_path, "base.json", base)
    breaking_file = _write(tmp_path, "breaking.json", breaking)
    same_file = _write(tmp_path, "same.json", same)
    bumped_file = _write(tmp_path, "bumped.json", bumped)

    assert diff_tool.main(["--base", str(base_file), "--head", str(same_file)]) == 0
    assert (
        diff_tool.main(
            [
                "--base",
                str(base_file),
                "--head",
                str(breaking_file),
                "--require-version-bump-on-breaking",
            ]
        )
        == 1
    )
    assert (
        diff_tool.main(
            [
                "--base",
                str(base_file),
                "--head",
                str(bumped_file),
                "--require-version-bump-on-breaking",
            ]
        )
        == 0
    )
    # Without the flag, breaking changes report but do not fail.
    assert diff_tool.main(["--base", str(base_file), "--head", str(breaking_file)]) == 0
    assert diff_tool.main(["--base", str(base_file), "--head", str(tmp_path / "nope.json")]) == 2


def test_cli_json_format_lists_changes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base = _doc(paths={"/a": {"get": _op()}})
    head = _doc(paths={"/a": {"get": _op()}, "/b": {"post": _op()}})
    base_file = _write(tmp_path, "base.json", base)
    head_file = _write(tmp_path, "head.json", head)
    assert (
        diff_tool.main(["--base", str(base_file), "--head", str(head_file), "--format", "json"])
        == 0
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["breaking"] == []
    assert [c["kind"] for c in payload["non_breaking"]] == ["path_added"]


# ---------------------------------------------------------------------------
# Per-target gate (issue #221): --target labels the report, gate unchanged
# ---------------------------------------------------------------------------


def test_target_labels_text_and_json_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``--target`` names the contract under comparison in both formats."""
    base = _doc(paths={"/a": {"get": _op()}})
    head = _doc(paths={"/a": {"get": _op()}})
    base_file = _write(tmp_path, "base.json", base)
    head_file = _write(tmp_path, "head.json", head)
    assert (
        diff_tool.main(["--base", str(base_file), "--head", str(head_file), "--target", "kernel"])
        == 0
    )
    assert "target: kernel" in capsys.readouterr().out
    assert (
        diff_tool.main(
            [
                "--base",
                str(base_file),
                "--head",
                str(head_file),
                "--target",
                "module:webhooks",
                "--format",
                "json",
            ]
        )
        == 0
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["target"] == "module:webhooks"
    assert payload["breaking"] == []


def test_target_gate_requires_bump_for_that_target(tmp_path: Path) -> None:
    """The version-bump gate works per target with the same exit codes."""
    base = _doc(paths={"/a": {"get": _op()}}, version="0.1.0")
    breaking = _doc(paths={}, version="0.1.0")
    bumped = _doc(paths={}, version="0.2.0")
    base_file = _write(tmp_path, "base.json", base)
    breaking_file = _write(tmp_path, "breaking.json", breaking)
    bumped_file = _write(tmp_path, "bumped.json", bumped)
    gate = ["--require-version-bump-on-breaking", "--target", "module:webhooks"]
    assert diff_tool.main(["--base", str(base_file), "--head", str(breaking_file), *gate]) == 1
    assert diff_tool.main(["--base", str(base_file), "--head", str(bumped_file), *gate]) == 0


# ---------------------------------------------------------------------------
# A module's break in the merged document (issue #546)
# ---------------------------------------------------------------------------

_KERNEL = "kernel"
Contract = dict[str, dict[str, object]]


def _contract() -> Contract:
    """Kernel and two modules; each has a path and a schema, one schema is in two."""

    def one(name: str, version: str, *shared: str) -> dict[str, object]:
        schemas = [name.title(), *shared]
        return _doc(
            paths={f"/{name}": {"get": _op()}},
            schemas={key: _schema({"old": {"type": "string"}}) for key in schemas},
            version=version,
        )

    return {
        _KERNEL: one(_KERNEL, "1.0", "Job"),
        "sales": one("sales", "0.1.0", "Job", "Made"),
        "payments": one("payments", "0.9.0", "Made"),
    }


def _raised(contract: Contract, module: str, version: str) -> None:
    contract[module]["info"]["version"] = version  # type: ignore[index]


def _without_path(contract: Contract, owner: str) -> None:
    contract[owner]["paths"] = {}


def _changed_schema(contract: Contract, name: str) -> None:
    """The field ``old`` is gone, wherever the schema is."""
    for document in contract.values():
        schemas = document["components"]["schemas"]  # type: ignore[index]
        if name in schemas:
            schemas[name] = _schema({"new": {"type": "string"}})


def _merged_gate(tmp_path: Path, base: Contract, head: Contract) -> int:
    """The gate on the merged document, called as CI calls it."""
    arguments = ["--require-version-bump-on-breaking"]
    for side, contract in (("base", base), ("head", head)):
        folder = tmp_path / side
        (folder / "modules").mkdir(parents=True)
        paths: dict[str, object] = {}
        schemas: dict[str, object] = {}
        for owner, document in contract.items():
            name = "kernel.v1.json" if owner == _KERNEL else f"modules/{owner}.json"
            _write(folder, name, document)
            paths |= document["paths"]  # type: ignore[operator]
            schemas |= document["components"]["schemas"]  # type: ignore[index]
        version = contract[_KERNEL]["info"]["version"]  # type: ignore[index]
        merged = _write(folder, "openapi.v1.json", _doc(paths, schemas, version))
        arguments += [f"--{side}", str(merged), f"--{side}-snapshots", str(folder)]
    return int(diff_tool.main(arguments))


@pytest.mark.parametrize("version", ["0.2.0", "0.10.0", "1.0.0"])
def test_a_break_in_a_module_goes_with_its_raised_version(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], version: str
) -> None:
    head = _contract()
    _without_path(head, "sales")
    _changed_schema(head, "Sales")
    _raised(head, "sales", version)
    assert _merged_gate(tmp_path, _contract(), head) == 0
    out = capsys.readouterr().out
    assert out.count("BREAKING") == out.count(f"(accepted: sales 0.1.0 -> {version})") == 2


@pytest.mark.parametrize("version", ["0.1.0", "0.0.9"])
def test_a_break_in_a_module_without_a_raised_version_fails(tmp_path: Path, version: str) -> None:
    head = _contract()
    _changed_schema(head, "Sales")
    _raised(head, "sales", version)
    assert _merged_gate(tmp_path, _contract(), head) == 1


def test_a_raised_module_version_does_not_allow_a_break_in_the_kernel(tmp_path: Path) -> None:
    for number, change in enumerate(
        (
            lambda contract: _without_path(contract, _KERNEL),
            lambda contract: _changed_schema(contract, "Kernel"),
        )
    ):
        head = _contract()
        change(head)
        _raised(head, "sales", "0.2.0")
        _raised(head, "payments", "1.0.0")
        assert _merged_gate(tmp_path / str(number), _contract(), head) == 1


@pytest.mark.parametrize("shared", ["Job", "Made"])
def test_a_break_in_a_shared_schema_fails_whoever_raised_a_version(
    tmp_path: Path, shared: str
) -> None:
    """``Job`` is the kernel's too, ``Made`` two modules'."""
    head = _contract()
    _changed_schema(head, shared)
    _raised(head, "sales", "0.2.0")
    _raised(head, "payments", "1.0.0")
    assert _merged_gate(tmp_path, _contract(), head) == 1


@pytest.mark.parametrize("change", ["taken over", "used by a second"])
def test_who_has_a_schema_is_asked_of_both_states(tmp_path: Path, change: str) -> None:
    base, head = _contract(), _contract()
    _raised(head, "sales", "0.2.0")
    if change == "taken over":  # the kernel gives it up to the module
        base[_KERNEL]["components"]["schemas"]["Sales"] = base["sales"]["components"][
            "schemas"
        ].pop("Sales")  # type: ignore[index]
    else:
        head["payments"]["components"]["schemas"]["Sales"] = {}  # type: ignore[index]
    _changed_schema(head, "Sales")
    assert _merged_gate(tmp_path, base, head) == 1


def test_of_two_broken_modules_both_have_to_raise_their_version(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    head = _contract()
    _changed_schema(head, "Sales")
    _changed_schema(head, "Payments")
    _raised(head, "sales", "0.2.0")
    assert _merged_gate(tmp_path / "one", _contract(), head) == 1
    refused = capsys.readouterr().err
    assert "Payments" in refused
    assert "Sales" not in refused
    _raised(head, "payments", "1.0.0")
    assert _merged_gate(tmp_path / "both", _contract(), head) == 0


def test_a_module_that_is_gone_raised_nothing(tmp_path: Path) -> None:
    head = _contract()
    del head["payments"]
    assert _merged_gate(tmp_path, _contract(), head) == 1


def test_without_the_snapshots_the_merged_document_needs_its_own_version(tmp_path: Path) -> None:
    base = _write(tmp_path, "base.json", _doc(paths={"/sales": {"get": _op()}}))
    head = _write(tmp_path, "head.json", _doc())
    call = ["--base", str(base), "--head", str(head), "--require-version-bump-on-breaking"]
    assert diff_tool.main(call) == 1


def test_the_snapshots_go_together_and_only_with_the_merged_document(tmp_path: Path) -> None:
    file = str(_write(tmp_path, "one.json", _doc()))
    call = ["--base", file, "--head", file, "--base-snapshots", str(tmp_path)]
    for more in ([], ["--head-snapshots", str(tmp_path), "--target", "kernel"]):
        with pytest.raises(SystemExit):
            diff_tool.main([*call, *more])
    # A folder without the snapshots is a mistake, not an empty contract.
    assert diff_tool.main([*call, "--head-snapshots", str(tmp_path)]) == 2
