from erp_core.definitions import Index, Table, column, descending


# Who, when, which entity and how many rows, with field names and never values.
# Append-only: erp_compliance.guards refuses updates and deletes.
class AnonymizationLog(Table):
    """The audit trail of anonymizations, append-only, so no entity may offer to edit it."""

    table = "compliance.anonymization_log"

    run_id = column.Link("compliance.anonymization_run", required=True, on_delete="cascade")
    requested_by = column.Uuid(required=True)
    scope = column.Json(default={})
    entity_key = column.Data(required=True)
    document_id = column.Uuid()  # any entity: `entity_key` names it
    rows_affected = column.Int(default=0)
    fields = column.MultiSelect(default=[])
    created_at = column.DateTime(required=True)

    checks = {
        "ck_anonymization_log_scope_object": "jsonb_typeof(scope) = 'object'",
        "ck_anonymization_log_entity_key_length": "char_length(entity_key) BETWEEN 1 AND 300",
        "ck_anonymization_log_rows_nonnegative": "rows_affected >= 0",
    }

    indexes = [Index("ix_anonymization_log_tenant_created", descending("created_at"))]
