from erp_core.definitions import Entity, FormView, Link, Section


class PaymentSettings(Entity):
    """Payment Settings: the per-tenant singleton (issue #61) holding the
    account the unallocated part of a payment posts to and the account
    realized exchange gains/losses post to. Both are optional: payments
    with no remainder or no FX difference never need them, and a payment
    that does refuses at submit with the field named when it is empty.
    """

    table = "payments.payment_settings"
    singleton = True

    advance_account = Link(
        "accounting.Account",
        label="Advance / clearing account",
        description="Receives the unallocated remainder (customer advance or supplier advance)",
    )
    exchange_gain_loss_account = Link(
        "accounting.Account",
        label="Exchange gain/loss account",
        description=(
            "Holds the base-currency difference when a foreign invoice is paid at another rate"
        ),
    )


class PaymentSettingsForm(FormView):
    entity = PaymentSettings

    sec_accounts = Section(
        PaymentSettings.advance_account, PaymentSettings.exchange_gain_loss_account, columns=2
    )
