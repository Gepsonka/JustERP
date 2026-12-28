from erp_core.definitions import (
    Check,
    Data,
    Date,
    DateTime,
    Entity,
    Link,
    LongText,
    Naming,
    Select,
    Stored,
)

PROVIDERS = ["ECB", "MNB"]
PROBLEMS = [
    "Not published yet",
    "Some rates missing",
    "Implausible change",
    "Bank unreachable",
    "Bank refused",
    "Unexpected answer",
    "Currency not offered",
    "No company currency",
    "Conflicting settings",
    "Rates being changed",
    "Internal error",
]


class RateSettings(Entity):
    """One company's automatic rates: which bank, which rate, on or off. The row
    appears with the company, switched off; everything below `enabled` is
    written by the fetch and shows how current the rates are.
    """

    table = "exchange_rates.rate_settings"
    label = "Automatic Rates"
    submittable = False
    people_only = True
    naming = Naming(series="FXA-.#####")
    title_field = "name"

    company = Link(
        "core.Company",
        required=True,
        unique=True,
        in_list_view=True,
        in_filter=True,
        on_delete="cascade",
    )
    enabled = Check(
        label="Fetch rates automatically",
        default=False,
        in_list_view=True,
        in_filter=True,
    )
    provider = Select(*PROVIDERS, required=True, default="ECB", in_list_view=True, in_filter=True)
    rate_type = Select("Mid", required=True, default="Mid", in_list_view=True)
    base_currency = Link(
        "masterdata.Currency",
        help="Rates are stored into this currency. Leave blank to use the currency of the company",
    )
    status = Select(
        "Off",
        "Waiting",
        "Up to date",
        "Incomplete",
        "Outdated",
        "Failed",
        read_only=True,
        in_list_view=True,
        in_filter=True,
        column=Stored(default="Off", nullable=False),
    )
    problem = Select(
        *PROBLEMS,
        read_only=True,
        in_list_view=True,
    )
    affected_currencies = LongText(
        label="Currencies concerned",
        read_only=True,
        help="These currencies keep their last known rate; see the latest rate fetch",
    )
    latest_rate_date = Date(
        label="Latest rates",
        read_only=True,
        in_list_view=True,
        help="Documents use these rates until newer ones arrive",
    )
    expected_rate_date = Date(label="Rates expected for", read_only=True)
    stored_currency = Data(label="Rates stored into", read_only=True)
    unquoted_currencies = LongText(
        label="Active currencies without a rate",
        read_only=True,
        help="The provider does not publish these; enter their rates by hand",
    )
    checked_at = DateTime(label="Last checked", read_only=True)
