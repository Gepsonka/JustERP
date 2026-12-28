from erp_core.definitions import Check, Data, Entity, Link, Naming


class Country(Entity):
    table = "masterdata.country"
    submittable = False
    people_only = False  # a scope may open it to programs
    naming = Naming(series="CTRY-.#####")
    title_field = "alpha2"
    search_fields = ["alpha2", "alpha3", "country_name"]

    alpha2 = Data(
        label="Alpha-2 code",
        required=True,
        unique=True,
        in_list_view=True,
        in_filter=True,
    )
    alpha3 = Data(
        label="Alpha-3 code",
        required=True,
        unique=True,
        in_list_view=True,
        in_filter=True,
    )
    country_name = Data(required=True, in_list_view=True, in_filter=True)
    numeric_code = Data(in_list_view=True)
    calling_code = Data(in_list_view=True)
    currency = Link("masterdata.Currency", in_list_view=True, in_filter=True)
    active = Check(default=True, in_list_view=True, in_filter=True)

    checks = {
        "ck_country_alpha2_format": "alpha2 ~ '^[A-Z]{2}$'",  # ISO 3166-1
        "ck_country_alpha3_format": "alpha3 ~ '^[A-Z]{3}$'",
        "ck_country_numeric_format": "numeric_code IS NULL OR numeric_code ~ '^[0-9]{3}$'",
    }
