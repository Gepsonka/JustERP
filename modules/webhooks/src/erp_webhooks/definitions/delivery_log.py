from erp_core.definitions import Index, Table, column, descending


# It holds status codes and shortened errors and responses, never a secret.
class DeliveryLog(Table):
    """The retry ledger admins read, one row per subscription and event."""

    table = "webhooks.delivery_log"

    # No link: the log outlives its subscription, and deleting one parks its
    # pending rows as dead (erp_webhooks.cleanup).
    subscription_id = column.Uuid(required=True)
    event_id = column.Uuid(required=True)  # no link: the outbox drops old events
    delivery_id = column.Uuid(required=True)  # its own id, sent to the receiver
    event_type = column.Data(required=True)
    payload = column.Json(default={})
    status = column.Select("pending", "failed", "succeeded", "dead", default="pending")
    attempts = column.Int(default=0)
    next_attempt_at = column.DateTime()
    last_status_code = column.Int()
    last_error = column.Text()
    last_response = column.Text()
    # What the content shows, by the names of the records. Once it was emptied,
    # `emptied_at` says so (erp_core.kernel.record_copies).
    records = column.MultiSelect(default=[])
    emptied_at = column.DateTime()
    created_at = column.DateTime(required=True)
    updated_at = column.DateTime(required=True)

    checks = {"ck_delivery_log_attempts": "attempts >= 0"}

    indexes = [
        Index("uq_delivery_log_delivery_id", "delivery_id", unique=True),
        # An event reaches a subscription once.
        Index("uq_delivery_log_subscription_event", "subscription_id", "event_id", unique=True),
        Index(
            "ix_delivery_log_subscription",
            "subscription_id",
            descending("created_at"),
            descending("delivery_id"),
        ),
        Index(
            "ix_delivery_log_retry",
            "status",
            "next_attempt_at",
            where="status IN ('pending', 'failed')",
        ),
    ]
