from erp_core.definitions import Table, column


class WebhookSecret(Table):
    """Encrypted signing secrets, apart from the subscription so that no read API returns them."""

    table = "webhooks.webhook_secret"
    primary_key = ["subscription_id"]

    subscription_id = column.Link(
        "webhooks.WebhookSubscription",
        required=True,
        on_delete="cascade",
    )
    secret_cipher = column.Text(required=True)
    created_at = column.DateTime(required=True)
    rotated_at = column.DateTime()
