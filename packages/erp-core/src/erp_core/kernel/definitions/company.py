from erp_core.definitions import Data, Entity, FormView, Naming, Section, Text


class Company(Entity):
    """Company: the tenant's own business. What stands on its documents (address,
    tax numbers, contact) is optional; an invoice keeps a copy of it from the day
    it is submitted (issue #527). The logo is a brand asset, not a field.
    The length limits stand in erp_core.countries.company too, which names the field.
    """

    table = "core.company"
    submittable = False
    people_only = True  # it says who issues the invoices, so people decide it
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
    address_line1 = Data(label="Address line 1")
    address_line2 = Data(label="Address line 2")
    city = Data()
    postal_code = Data()
    tax_id = Data(
        label="Tax number",
        description="The number the tax office of the country gave the company",
    )
    vat_id = Data(
        label="VAT ID",
        description="A second number for trade with other countries, such as the EU VAT number",
        help="A second tax number for trade with other countries, such as the EU VAT number.",
    )
    registration_number = Data(description="Number in the company register")
    email = Data()
    phone = Data()
    website = Data()

    checks = {
        "ck_company_language_shape": (
            "language IS NULL OR language ~ '^[A-Za-z]{2,3}(-[A-Za-z]{2,4})?$'"
        ),
        "ck_company_currency_shape": "currency IS NULL OR currency ~ '^[A-Z]{3}$'",
        "ck_company_address_line1_length": "char_length(address_line1) <= 200",
        "ck_company_address_line2_length": "char_length(address_line2) <= 200",
        "ck_company_city_length": "char_length(city) <= 100",
        "ck_company_postal_code_length": "char_length(postal_code) <= 20",
        "ck_company_tax_id_length": "char_length(tax_id) <= 50",
        "ck_company_vat_id_length": "char_length(vat_id) <= 50",
        "ck_company_registration_number_length": "char_length(registration_number) <= 50",
        "ck_company_email_length": "char_length(email) <= 320",
        "ck_company_phone_length": "char_length(phone) <= 50",
        "ck_company_website_length": "char_length(website) <= 200",
    }


class CompanyForm(FormView):
    """Company form (issue #527): what every document needs first, then what the documents show
    about the company. Nothing below the name is required.
    """

    entity = Company

    sec_main = Section(
        Company.company_name, Company.country, Company.language, Company.currency, columns=2
    )
    sec_address = Section(
        Company.address_line1,
        Company.address_line2,
        Company.postal_code,
        Company.city,
        label="Address",
        columns=2,
    )
    sec_numbers = Section(
        Company.tax_id,
        Company.vat_id,
        Company.registration_number,
        label="Tax and registration",
        columns=2,
    )
    sec_contact = Section(Company.email, Company.phone, Company.website, label="Contact", columns=2)
