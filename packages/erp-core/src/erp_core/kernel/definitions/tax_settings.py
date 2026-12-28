from erp_core.definitions import Data, Entity, FormView, Section


class TaxSettings(Entity):
    """Tax Settings: the kernel's per-tenant singleton (issue #63,
    ARCHITECTURE.md §20) selecting the active tax provider. The code is
    plain data because the kernel never names a country module: an empty
    value or `simple` uses the built-in percentage fallback, and a country
    pack registers `tax.provider.<code>` (for example `hu`).
    """

    table = "core.tax_settings"
    singleton = True

    provider = Data(
        label="Tax provider",
        default="",
        description="Provider code; empty means no explicit choice (country packs may suggest one)",
    )


class TaxSettingsForm(FormView):
    entity = TaxSettings

    sec_provider = Section(TaxSettings.provider, columns=1)
