from erp_core.definitions import (
    Check,
    Columns,
    Data,
    Entity,
    FormView,
    Link,
    ListView,
    Naming,
    Section,
    Tab,
    descending,
)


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


class CountryForm(FormView):
    entity = Country

    tab_details = Tab("Details")
    sec_main = Section(
        Country.alpha2,
        Country.alpha3,
        Country.country_name,
        Country.numeric_code,
        Country.calling_code,
        Country.currency,
        Country.active,
        columns=2,
    )


class CountryList(ListView):
    entity = Country

    tbl_countries = Columns(
        Country.alpha2,
        Country.alpha3,
        Country.country_name,
        Country.calling_code,
        Country.currency,
        Country.active,
        sort=descending("modified_at"),
    )
