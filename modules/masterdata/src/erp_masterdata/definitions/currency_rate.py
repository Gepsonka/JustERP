from erp_core.definitions import (
    Columns,
    Data,
    Date,
    Decimal,
    Entity,
    FormView,
    Index,
    Link,
    ListView,
    Naming,
    Section,
    Tab,
    descending,
)


class CurrencyRate(Entity):
    table = "masterdata.currency_rate"
    submittable = False
    people_only = False  # a scope may open it to programs
    naming = Naming(series="FX-.YYYY.-.#####")

    from_currency = Link("masterdata.Currency", required=True, in_list_view=True, in_filter=True)
    to_currency = Link("masterdata.Currency", required=True, in_list_view=True, in_filter=True)
    rate_date = Date(required=True, in_list_view=True, in_filter=True)
    rate = Decimal(required=True, in_list_view=True)
    source = Data(in_list_view=True)

    checks = {
        "ck_currency_rate_positive": "rate > 0",
        "ck_currency_rate_pair": "from_currency <> to_currency",
    }

    indexes = [
        # One quote per pair and day; a removed quote can be entered again.
        Index(
            "uq_currency_rate_pair_day",
            "from_currency",
            "to_currency",
            "rate_date",
            unique=True,
            where="deleted_at IS NULL",
        ),
        # The rate lookup: the latest quote of a pair on or before a day.
        Index("ix_currency_rate_lookup", "from_currency", "to_currency", descending("rate_date")),
    ]


class CurrencyRateForm(FormView):
    entity = CurrencyRate

    tab_details = Tab("Details")
    sec_main = Section(
        CurrencyRate.from_currency,
        CurrencyRate.to_currency,
        CurrencyRate.rate_date,
        CurrencyRate.rate,
        CurrencyRate.source,
        columns=2,
    )


class CurrencyRateList(ListView):
    """Rates are append-only history; the default sort shows the newest quote first."""

    entity = CurrencyRate

    tbl_currency_rates = Columns(
        CurrencyRate.from_currency,
        CurrencyRate.to_currency,
        CurrencyRate.rate_date,
        CurrencyRate.rate,
        CurrencyRate.source,
        sort=descending("modified_at"),
    )
