from erp_core.definitions import Entity, Naming, Text


class Company(Entity):
    table = "core.company"
    submittable = False
    people_only = False  # a scope may open it to programs
    naming = Naming(series="COMP-.#####")

    company_name = Text(required=True, in_list_view=True)
    country = Text(
        in_list_view=True,
        description="ISO 3166-1 alpha-2 code; selects the country pack defaults",
    )
    language = Text(description="Default document/report language; empty follows the country pack")
    currency = Text(
        description=(
            "Default document currency, and the currency of the books until the first posting;"
            " empty follows the country pack. A company that only bills in another currency sets"
            " the base currency in Invoice Settings first"
        ),
        help=(
            "Default currency of documents. Until the first posting it also decides the currency of"
            " the books. If you only bill in another currency, set the base currency in Invoice"
            " Settings first. Empty follows the country pack."
        ),
    )
    time_zone = Text(
        description=(
            "IANA name; for everybody who has not set their own in the profile, and for work that"
            " nobody starts, such as schedules"
        ),
        help=(
            "A name such as Europe/Budapest. It applies to everybody who has not set their own"
            " time zone in the profile."
        ),
    )

    checks = {
        "ck_company_language_shape": (
            "language IS NULL OR language ~ '^[A-Za-z]{2,3}(-[A-Za-z]{2,4})?$'"
        ),
        "ck_company_currency_shape": "currency IS NULL OR currency ~ '^[A-Z]{3}$'",
        "ck_company_time_zone_length": "char_length(time_zone) BETWEEN 1 AND 64",
    }
