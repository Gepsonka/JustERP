"""Pure unit tests for the write spec's read-only bookkeeping (issue #274).

No database: ``WriteSpec`` is built from compiled metadata objects directly.
Read-only stored fields stay readable (columns, types, child targets) while
leaving the write model, and ``allow_on_submit`` registers for writable
table/attachment/image fields but never for read-only ones.
"""

from __future__ import annotations

from erp_api.models import WriteSpec
from erp_api.resource.read import _known_field_names
from erp_core.metadata.compiler import CompiledEntity, CompiledField


def _field(name: str, type: str, **kwargs: object) -> CompiledField:
    return CompiledField(
        name=name,
        type=type,
        label=name,
        storage="column" if type not in ("table", "computed", "attachment", "image") else "virtual",
        module="t",
        **kwargs,  # type: ignore[arg-type]
    )


def _spec() -> WriteSpec:
    return WriteSpec(
        CompiledEntity(
            key="t.G",
            module="t",
            table="t.g",
            label="G",
            metadata_version=1,
            fields=[
                _field("title", "data", allow_on_submit=True),
                _field("balance", "decimal", read_only=True),
                _field("secret", "decimal", read_only=True, permlevel=1),
                _field("kind", "select", read_only=True),
                _field("calc", "computed", read_only=True),
                _field("lines", "table", target="t.Line", allow_on_submit=True),
                _field("locked", "table", target="t.Line", read_only=True),
                _field("files", "attachment", allow_on_submit=True),
                _field("photo", "image", read_only=True),
            ],
        )
    )


def test_allow_on_submit_registers_writable_tables_and_files() -> None:
    spec = _spec()
    assert spec.allow_on_submit == {"title", "lines", "files"}


def test_read_only_tables_stay_listed_but_leave_the_write_split() -> None:
    spec = _spec()
    assert spec.child_targets == {"lines": "t.Line", "locked": "t.Line"}
    assert spec.writable_child_targets == {"lines": "t.Line"}
    assert "locked" in spec.read_only
    assert "locked" not in spec.writable


def test_read_only_scalars_stay_readable_but_unwritable() -> None:
    spec = _spec()
    assert "balance" in spec.column_fields
    assert "balance" in spec.field_types
    assert "secret" in spec.field_types
    assert "balance" not in spec.writable
    assert "calc" not in spec.column_fields
    assert "calc" not in spec.field_types


def test_known_field_names_excludes_computed() -> None:
    known = _known_field_names(_spec())
    for name in ("title", "balance", "lines", "locked", "files", "photo"):
        assert name in known
    assert "calc" not in known
