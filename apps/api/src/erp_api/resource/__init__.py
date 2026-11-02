"""Generic resource API v0 (issue #10, ``ARCHITECTURE.md`` §12).

One set of endpoints serves every entity from its compiled metadata, for
``core.Company`` first and every later entity unchanged:

- ``GET /api/v1/resource/{entity}`` — keyset-paginated list with filter DSL
- ``GET /api/v1/resource/{entity}/search?q=`` — autocomplete over
  ``search_fields``/``title_field`` (issue #25)
- ``POST /api/v1/resource/{entity}`` — create (201)
- ``GET /api/v1/resource/{entity}/{id}`` — read one
- ``PATCH /api/v1/resource/{entity}/{id}`` — optimistic-locking update

Writes run the §11 lifecycle (defaults, naming, ``before_validate`` /
``validate`` / ``before_insert`` / INSERT / ``after_insert`` and the update
counterpart) through the controller and hook registries, with the audit
trigger and one outbox row in the same transaction. Link fields (issue #25,
§11 step 9) verify every referenced document exists and is visible to the
caller — same tenant, a read grant, and the target's record rules — and
rejections are 400s naming the field. Filters and ``order_by`` accept dot
paths one or two levels deep through declared link fields; each join applies
the target entity's tenant scope, record rules and field permissions.
SQL identifiers come
only from compiled metadata and are validated; every value is a bound
parameter. Soft-deleted rows (``deleted_at``) are never visible.

Permission enforcement (issue #26, ``ARCHITECTURE.md`` §15): every route
needs an authenticated tenant member (transaction dependency) plus a role
grant for the entity and right (403 otherwise, naming only entity and
right). Record rules AND into every query — a row hidden by a rule reads
as 404, never 403 — responses omit fields above the caller's permlevel,
and writes to such fields are 400.
"""

from erp_api.resource.comments import (
    create_comment,
    delete_comment,
    list_comments,
    list_mentionable,
    patch_comment,
)
from erp_api.resource.common import CHILD_LINK_COLUMNS
from erp_api.resource.compiled import CompiledRequest, EngineHandle
from erp_api.resource.errors import (
    check_text_values,
    coerce_column_values,
    data_violation_error,
    reraise_db_error,
    unique_conflict_error,
    validate_write_values,
)
from erp_api.resource.filters import _parse_order_by
from erp_api.resource.lifecycle import (
    amend_document,
    cancel_document,
    delete_document,
    submit_document,
)
from erp_api.resource.read import list_documents, read_document, search_documents
from erp_api.resource.routes import router
from erp_api.resource.write import RequestHookContext, create_document, patch_document

__all__ = [
    "CHILD_LINK_COLUMNS",
    "CompiledRequest",
    "EngineHandle",
    "RequestHookContext",
    "_parse_order_by",
    "amend_document",
    "cancel_document",
    "check_text_values",
    "coerce_column_values",
    "create_comment",
    "create_document",
    "data_violation_error",
    "delete_comment",
    "delete_document",
    "list_comments",
    "list_documents",
    "list_mentionable",
    "patch_comment",
    "patch_document",
    "read_document",
    "reraise_db_error",
    "router",
    "search_documents",
    "submit_document",
    "unique_conflict_error",
    "validate_write_values",
]
