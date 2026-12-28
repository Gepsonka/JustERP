from erp_core.definitions import (
    Check,
    Data,
    Date,
    DateTime,
    Decimal,
    Entity,
    Index,
    Int,
    Link,
    Naming,
    Select,
)

from .rate_settings import PROVIDERS


class FetchedRate(Entity):
    """Where an automatic rate came from: one row per rate this module wrote into
    masterdata.CurrencyRate, with what the bank published and when it was
    fetched. `written_version` is the version of that write: a rate whose
    version moved on was changed by a person and is never touched again.
    """

    table = "exchange_rates.fetched_rate"
    label = "Rate Origin"
    submittable = False
    naming = Naming(series="FXO-.YYYY.-.#####")
    title_field = "name"

    from_currency = Link(
        "masterdata.Currency",
        required=True,
        read_only=True,
        in_list_view=True,
        in_filter=True,
    )
    to_currency = Link(
        "masterdata.Currency",
        required=True,
        read_only=True,
        in_list_view=True,
        in_filter=True,
    )
    rate_date = Date(required=True, read_only=True, in_list_view=True, in_filter=True)
    rate = Decimal(required=True, read_only=True, in_list_view=True)
    provider = Select(
        *PROVIDERS,
        required=True,
        read_only=True,
        in_list_view=True,
        in_filter=True,
    )
    rate_type = Select("Mid", required=True, read_only=True)
    method = Select(
        "Published",
        "Inverted",
        "Cross rate",
        label="How it was calculated",
        required=True,
        read_only=True,
        in_list_view=True,
    )
    published = Data(label="Published by the bank", read_only=True, in_list_view=True)
    fetched_at = DateTime(label="Fetched", read_only=True, in_list_view=True)
    replaced_by_person = Check(
        label="Replaced by your own rate",
        default=False,
        read_only=True,
        in_list_view=True,
        in_filter=True,
    )
    currency_rate = Link(
        "masterdata.CurrencyRate",
        required=True,
        read_only=True,
        on_delete="cascade",
    )
    written_version = Int(label="Version written", required=True, read_only=True)
    rate_fetch = Link("exchange_rates.RateFetch", read_only=True, on_delete="set_null")

    checks = {"ck_fetched_rate_positive": "rate > 0"}

    indexes = [
        Index(
            "uq_fetched_rate_pair_day",
            "from_currency",
            "to_currency",
            "rate_date",
            unique=True,
            where="deleted_at IS NULL",
        ),
    ]
