from erp_core.definitions import (
    Check,
    Columns,
    Date,
    DateTime,
    Entity,
    FormView,
    Index,
    Int,
    Link,
    ListView,
    LongText,
    Naming,
    Section,
    Select,
    Stored,
    Tab,
    descending,
)

from .rate_settings import PROBLEMS, PROVIDERS


class RateFetch(Entity):
    """The log of fetches. The schedule keeps one row per company and publication
    day (`attempts` counts the tries); a person who creates a row asks for a
    fetch now, and the worker fills in the rest. `depends_on` keeps those fields
    off the form until there is something to show.
    """

    table = "exchange_rates.rate_fetch"
    submittable = False
    people_only = False  # a scope may open it to programs
    naming = Naming(series="FXF-.YYYY.-.#####")
    title_field = "name"

    company = Link(
        "core.Company",
        required=True,
        in_list_view=True,
        in_filter=True,
        on_delete="cascade",
    )
    accept_changes = Check(
        label="Accept large changes",
        default=False,
        help=(
            "Store rates that were held back because they moved more than 20 percent. Compare them"
            " with the website of the bank first"
        ),
    )
    started_by = Select(
        "Person",
        "Schedule",
        read_only=True,
        in_list_view=True,
        in_filter=True,
        depends_on="doc.status",
        column=Stored(default="Person", nullable=False),
    )
    status = Select(
        "Queued",
        "Succeeded",
        "Incomplete",
        "Not published",
        "Failed",
        read_only=True,
        in_list_view=True,
        in_filter=True,
        depends_on="doc.status",
        column=Stored(default="Queued", nullable=False),
    )
    provider = Select(
        *PROVIDERS,
        read_only=True,
        in_list_view=True,
        in_filter=True,
        depends_on="doc.status",
    )
    rate_type = Select("Mid", read_only=True, depends_on="doc.status")
    expected_date = Date(
        label="Rates expected for",
        read_only=True,
        in_list_view=True,
        depends_on="doc.status",
    )
    latest_date = Date(
        label="Latest rates received",
        read_only=True,
        in_list_view=True,
        depends_on="doc.status",
    )
    attempts = Int(read_only=True, depends_on="doc.status", column=Stored(default=0))
    finished_at = DateTime(
        label="Finished",
        read_only=True,
        in_list_view=True,
        depends_on="doc.status",
    )
    next_attempt_at = DateTime(label="Next attempt", read_only=True, depends_on="doc.status")
    problem = Select(
        *PROBLEMS,
        read_only=True,
        in_list_view=True,
        depends_on="doc.status",
    )
    details = LongText(label="Technical details", read_only=True, depends_on="doc.status")
    rates_added = Int(read_only=True, depends_on="doc.status", column=Stored(default=0))
    rates_corrected = Int(read_only=True, depends_on="doc.status", column=Stored(default=0))
    rates_unchanged = Int(read_only=True, depends_on="doc.status", column=Stored(default=0))
    rates_kept = Int(
        label="Your own rates kept",
        read_only=True,
        depends_on="doc.status",
        column=Stored(default=0),
    )
    affected_currencies = LongText(
        label="Currencies concerned",
        read_only=True,
        depends_on="doc.status",
    )
    unquoted_currencies = LongText(
        label="Active currencies without a rate",
        read_only=True,
        depends_on="doc.status",
    )

    indexes = [
        Index(
            "uq_rate_fetch_schedule_day",
            "company",
            "expected_date",
            unique=True,
            where="started_by = 'Schedule' AND deleted_at IS NULL",
        ),
    ]


class RateFetchForm(FormView):
    entity = RateFetch

    tab_details = Tab("Details")
    sec_main = Section(
        RateFetch.company,
        RateFetch.accept_changes,
        RateFetch.started_by,
        RateFetch.status,
        RateFetch.problem,
        RateFetch.provider,
        RateFetch.rate_type,
        RateFetch.expected_date,
        RateFetch.latest_date,
        RateFetch.finished_at,
        RateFetch.next_attempt_at,
        RateFetch.attempts,
        RateFetch.affected_currencies,
        RateFetch.rates_added,
        RateFetch.rates_corrected,
        RateFetch.rates_unchanged,
        RateFetch.rates_kept,
        RateFetch.unquoted_currencies,
        RateFetch.details,
        columns=2,
    )


class RateFetchList(ListView):
    entity = RateFetch

    tbl_rate_fetch = Columns(
        RateFetch.company,
        RateFetch.status,
        RateFetch.problem,
        RateFetch.provider,
        RateFetch.expected_date,
        RateFetch.latest_date,
        RateFetch.started_by,
        RateFetch.finished_at,
        sort=descending("modified_at"),
    )
