"""Report-execution seam for modules (issue #294, ``ARCHITECTURE.md`` §18).

Public, documented entry points covering what the reporting module needs
from the generic resource engine: visible-rows scope, dot-path projection
and multi-measure aggregates (built for issue #53, kept stable here).

Import engine helpers for report execution only through this module —
never through ``erp_api.resource.<submodule>`` privates::

    from erp_api.resource.reporting import compile_list_filter, read_spec

Stability promise: the kernel may refactor, rename or move the underlying
``_``-private engine internals at any time, but the names re-exported here
keep their signatures and semantics. A breaking change rides a major
version with a migration note; ``grep "import _"`` over a module that
uses only this seam stays empty.
"""

from __future__ import annotations

from erp_api.resource.aggregate import (
    _OTHER_KEY as OTHER_KEY,
)
from erp_api.resource.aggregate import (
    _aggregate_sql as aggregate_sql,
)
from erp_api.resource.aggregate import (
    _date_groups as date_groups,
)
from erp_api.resource.aggregate import (
    _link_labels as link_labels,
)
from erp_api.resource.aggregate import (
    _resolve_group_field as resolve_group_field,
)
from erp_api.resource.aggregate import (
    _resolve_measure_field as resolve_measure_field,
)
from erp_api.resource.aggregate import (
    _text_label as text_label,
)
from erp_api.resource.common import (
    _check_identifier as check_identifier,
)
from erp_api.resource.common import (
    _json_body as json_body,
)
from erp_api.resource.common import (
    _offset_placeholders as offset_placeholders,
)
from erp_api.resource.common import (
    _row_to_document as row_to_document,
)
from erp_api.resource.common import (
    _split_table as split_table,
)
from erp_api.resource.compiled import (
    _bundle_for as bundle_for,
)
from erp_api.resource.compiled import (
    _ensure_any_grant as ensure_any_grant,
)
from erp_api.resource.compiled import (
    _qualified as qualified,
)
from erp_api.resource.compiled import (
    _read_spec as read_spec,
)
from erp_api.resource.compiled import (
    _readable_names as readable_names,
)
from erp_api.resource.compiled import (
    _record_clause as record_clause,
)
from erp_api.resource.compiled import (
    _strip_unreadable as strip_unreadable,
)
from erp_api.resource.filters import (
    _compile_list_filter as compile_list_filter,
)
from erp_api.resource.filters import (
    _resolve_sort as resolve_sort,
)

__all__ = [
    "OTHER_KEY",
    "aggregate_sql",
    "bundle_for",
    "check_identifier",
    "compile_list_filter",
    "date_groups",
    "ensure_any_grant",
    "json_body",
    "link_labels",
    "offset_placeholders",
    "qualified",
    "read_spec",
    "readable_names",
    "record_clause",
    "resolve_group_field",
    "resolve_measure_field",
    "resolve_sort",
    "row_to_document",
    "split_table",
    "strip_unreadable",
    "text_label",
]
