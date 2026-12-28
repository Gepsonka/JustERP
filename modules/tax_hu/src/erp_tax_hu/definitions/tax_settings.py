from erp_core.definitions import Check, Data, Entity, Link


class TaxSettings(Entity):
    """Hungary Tax Settings (issue #63): the pack's per-tenant singleton. The
    active provider itself lives in the kernel `core.TaxSettings`; this page
    holds the default category, whether an explicit line rate may override
    the stored rates, and the output/input VAT accounts. Empty accounts fall
    back to Invoice Settings and then the seeded chart.
    """

    table = "tax_hu.tax_settings"
    label = "Hungarian VAT Settings"
    singleton = True

    default_category = Data(
        required=True,
        default="standard",
        description="Category code used when a line does not name one (for example standard)",
    )
    allow_line_override = Check(
        label="Allow line rate override",
        default=True,
        description="When false, an explicit line tax rate is refused",
    )
    output_tax_account = Link(
        "accounting.Account",
        label="Output VAT account",
        description="Credited by sales VAT; falls back to Invoice Settings then the chart",
    )
    input_tax_account = Link(
        "accounting.Account",
        label="Input VAT account",
        description=(
            "Debited by purchase VAT and reverse charge; falls back to Invoice Settings then the"
            " chart"
        ),
    )
