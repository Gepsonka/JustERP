from erp_core.definitions import Currency, Data, Entity, Index, Select, Stored


class PaymentAllocation(Entity):
    """Payment Allocation: one invoice settled by a Payment Entry (issue #61).
    A child table: rows are written only through the parent payment's
    `allocations` field and freeze once the payment submits. `invoice_type`
    picks Sales Invoice or Purchase Invoice; the UUID stays plain data so
    this module does not own the invoice tables (the database guard checks
    the invoice exists, is submitted, has the currency and enough
    outstanding amount).
    """

    table = "payments.payment_allocation"
    is_child = True

    # the form suggests it, the writer must say it
    invoice_type = Select(
        "Sales Invoice",
        "Purchase Invoice",
        required=True,
        default="Sales Invoice",
        in_list_view=True,
        column=Stored(default=None),
    )
    # no link: `invoice_type` names one of two entities
    invoice = Data(
        required=True,
        in_list_view=True,
        column=Stored(type="uuid"),
        description="UUID of the allocated invoice",
    )
    invoice_name = Data(
        in_list_view=True,
        description="Display name of the allocated invoice (for example SINV-2026-00001)",
    )
    allocated_amount = Currency(
        required=True,
        in_list_view=True,
        currency_field="parent.currency_code",
    )
    invoice_base_amount = Currency(
        read_only=True,
        company_currency=True,
        column=Stored(default=0),
        description="Base-currency amount settled at the invoice's own rate (server-managed)",
    )

    checks = {
        "ck_payment_allocation_amount": (
            "allocated_amount > 0 AND allocated_amount < 10000000000000000"
        ),
        "ck_payment_allocation_invoice_base": (
            "invoice_base_amount >= 0 AND invoice_base_amount < 10000000000000000"
        ),
    }

    indexes = [
        # one row per invoice in a payment
        Index(
            "uq_payment_allocation_invoice",
            "parent_id",
            "parent_field",
            "invoice",
            unique=True,
            where="deleted_at IS NULL",
        ),
    ]
