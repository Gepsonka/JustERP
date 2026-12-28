from erp_core.definitions import (
    Check,
    Columns,
    Data,
    Date,
    DateTime,
    Decimal,
    Entity,
    FormView,
    Index,
    Int,
    Link,
    ListView,
    Naming,
    Section,
    Select,
    Tab,
    descending,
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


class FetchedRateForm(FormView):
    entity = FetchedRate

    tab_details = Tab("Details")
    sec_main = Section(
        FetchedRate.from_currency,
        FetchedRate.to_currency,
        FetchedRate.rate_date,
        FetchedRate.rate,
        columns=2,
    )
    sec_origin = Section(
        FetchedRate.provider,
        FetchedRate.rate_type,
        FetchedRate.published,
        FetchedRate.method,
        FetchedRate.fetched_at,
        FetchedRate.replaced_by_person,
        FetchedRate.currency_rate,
        FetchedRate.rate_fetch,
        label="Origin",
        columns=2,
    )


class FetchedRateList(ListView):
    entity = FetchedRate

    tbl_fetched_rate = Columns(
        FetchedRate.from_currency,
        FetchedRate.to_currency,
        FetchedRate.rate_date,
        FetchedRate.rate,
        FetchedRate.provider,
        FetchedRate.method,
        FetchedRate.published,
        FetchedRate.fetched_at,
        FetchedRate.replaced_by_person,
        sort=descending(FetchedRate.rate_date),
    )
