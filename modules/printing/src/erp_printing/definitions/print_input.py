from erp_core.definitions import Table, column


# Apart from the job, because the audit trail and the tenant export keep every
# column of a job for ever. The row is deleted in the transaction that ends the print.
class PrintInput(Table):
    """What a waiting print shows, as its requester was allowed to read it; never audited."""

    table = "printing.print_input"
    primary_key = ["print_id"]

    print_id = column.Uuid(required=True)  # a print job or a batch
    content = column.Json(required=True)
    created_at = column.DateTime(required=True)
