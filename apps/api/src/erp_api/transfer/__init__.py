"""Bulk import/export through the single write path (issue #52).

CSV/XLSX data moves in and out through the same engine code the generic
resource API uses: imports call :func:`create_document` /
:func:`patch_document` row by row (hooks, validation, naming, permission
checks, record rules and audit all run exactly as for API calls), and
exports page through :func:`list_documents` (record rules, permlevels and
hidden fields apply exactly as in the list).

Endpoints live in :mod:`erp_api.transfer.routes` (``/api/v1/import/...``
and ``/api/v1/export/...``); the transfer state (uploaded file, results,
progress) lives on ``core.transfer_job`` rows until attachments (#34)
provide a file store.
"""

from erp_api.transfer.routes import router

__all__ = ["router"]
