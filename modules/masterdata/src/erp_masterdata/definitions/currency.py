from erp_core.definitions import (
    Check,
    Columns,
    Data,
    Entity,
    FormView,
    Int,
    ListView,
    Naming,
    Section,
    Select,
    Tab,
    descending,
)


class Currency(Entity):
    table = "masterdata.currency"
    submittable = False
    people_only = False  # a scope may open it to programs
    naming = Naming(series="CURR-.#####")
    title_field = "code"
    search_fields = ["code", "currency_name"]

    code = Data(required=True, unique=True, in_list_view=True, in_filter=True)
    currency_name = Data(required=True, in_list_view=True, in_filter=True)
    symbol = Data(in_list_view=True)
    decimal_places = Int(required=True, default=2, in_list_view=True)
    rounding = Select(
        "half_up",
        "half_even",
        "up",
        "down",
        label="Rounding rule",
        default="half_up",
        in_list_view=True,
    )
    active = Check(default=True, in_list_view=True, in_filter=True)

    checks = {
        "ck_currency_decimal_places": "decimal_places BETWEEN 0 AND 6",
        "ck_currency_code_format": "code ~ '^[A-Z]{3}$'",  # ISO 4217
    }


class CurrencyForm(FormView):
    entity = Currency

    tab_details = Tab("Details")
    sec_main = Section(
        Currency.code,
        Currency.currency_name,
        Currency.symbol,
        Currency.decimal_places,
        Currency.rounding,
        Currency.active,
        columns=2,
    )


class CurrencyList(ListView):
    entity = Currency

    tbl_currencies = Columns(
        Currency.code,
        Currency.currency_name,
        Currency.symbol,
        Currency.decimal_places,
        Currency.rounding,
        Currency.active,
        sort=descending("modified_at"),
    )
