"""What the module adds, that its metadata fits its code, and its absence."""

from __future__ import annotations

from pathlib import Path

from erp_core.definitions.loader import load_definitions, module_folders
from erp_core.modules.manifest import ModuleManifest
from erp_core.modules.registration import ModuleEntry, register_modules
from erp_exchange_rates import module
from erp_exchange_rates.providers import PROVIDERS, default_provider
from erp_masterdata import module as masterdata

MODULE_DIR = Path(__file__).parents[1]


def _choices(entity: str, field: str) -> list[str]:
    shipped = load_definitions(module_folders("exchange_rates", MODULE_DIR)).entities
    [data] = [item.definition.to_json() for item in shipped if item.definition.key == entity]
    choices: list[str] = next(item for item in data["fields"] if item["name"] == field)["options"][
        "choices"
    ]
    return choices


def _entries() -> dict[str, ModuleEntry]:
    return {
        "masterdata": ModuleEntry(ModuleManifest(name="masterdata", version="0.1.0"), masterdata),
        "exchange_rates": ModuleEntry(
            ModuleManifest(
                name="exchange_rates",
                version="0.1.0",
                depends=("masterdata",),
                provides_features=("exchange_rates.automatic",),
            ),
            module,
        ),
    }


async def test_the_module_registers_its_jobs_and_no_routes() -> None:
    result = await register_modules(_entries())
    assert {job.name for job in result.jobs} == {
        "exchange_rates.fetch_due",
        "exchange_rates.fetch_now",
    }
    assert [item.name for item in result.scheduled] == ["exchange_rates.fetch_due"]
    assert result.routers == ()
    # They wait for a bank, so they must not hold a database transaction.
    for name in ("exchange_rates.fetch_due", "exchange_rates.fetch_now"):
        assert result.jobs_registry.get(name)[0].transaction is False
    # One job per tenant and hour: a slow bank must not hold up mail and ledgers.
    ((schedule, _),) = result.schedules.ordered()
    assert schedule.queue == "long"


async def test_without_the_module_nothing_of_it_is_there() -> None:
    entries = _entries()
    del entries["exchange_rates"]
    result = await register_modules(entries)
    assert result.scheduled == ()
    assert "exchange_rates.automatic" not in result.features.features()
    assert result.hooks.hooks_for("masterdata.CurrencyRate", "before_validate") == []


def test_every_provider_and_rate_type_is_a_choice() -> None:
    for name in ("RateSettings", "RateFetch", "FetchedRate"):
        entity = f"exchange_rates.{name}"
        assert _choices(entity, "provider") == list(PROVIDERS)
        types = _choices(entity, "rate_type")
        assert all(provider.rate_types <= set(types) for provider in PROVIDERS.values())


def test_the_default_bank_follows_the_currency() -> None:
    assert default_provider("HUF") == "MNB"
    assert default_provider("EUR") == "ECB"
    assert default_provider(None) == "ECB"
