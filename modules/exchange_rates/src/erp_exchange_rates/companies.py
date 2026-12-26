"""Companies and their rate settings: what to fetch, into which currency."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Any, Final, Protocol
from uuid import UUID

from erp_core.countries import resolve_country_pack
from erp_core.naming import allocate_name
from erp_core.sdk import insert

from erp_exchange_rates.providers import default_provider
from erp_exchange_rates.tables import RATE_SETTINGS

if TYPE_CHECKING:
    from erp_core.sdk import ServiceRegistry

__all__ = [
    "CURRENCY_SERVICE",
    "CompanyRates",
    "Currencies",
    "company_rates",
    "conflicting_company",
    "ensure_settings",
    "rival_company",
]

#: Masterdata's currency service (a hard dependency of this module).
CURRENCY_SERVICE: Final = "masterdata.currency"

_SETTINGS_SERIES: Final = "FXA-.#####"


@dataclass(frozen=True, slots=True)
class Currencies:
    """The tenant's active currencies, both ways round."""

    ids: Mapping[str, UUID]
    codes: Mapping[UUID, str]

    @classmethod
    async def load(cls, connection: Any, service: Any, *, tenant_id: UUID) -> Currencies:
        """Read them through masterdata's service."""
        ids: dict[str, UUID] = await service.currency_ids(connection, tenant_id=tenant_id)
        return cls(ids, {currency_id: code for code, currency_id in ids.items()})


@dataclass(frozen=True, slots=True)
class CompanyRates:
    """One company's settings with its base currency worked out."""

    settings_id: UUID
    company_id: UUID
    company_name: str
    enabled: bool
    provider: str
    rate_type: str
    #: Code of the currency rates are stored into; ``None`` when unknown.
    base_currency: str | None
    status: str
    latest_rate_date: date | None
    stored_currency: str | None
    problem: str | None
    unquoted: frozenset[str]

    @property
    def choice(self) -> tuple[bool, str, str, str | None]:
        """What a fetch depends on; a change while fetching voids the answer."""
        return self.enabled, self.provider, self.rate_type, self.base_currency


class _Row(Protocol):
    def __getitem__(self, key: str, /) -> Any: ...


def _company_currency(row: _Row, services: ServiceRegistry | None) -> str | None:
    """The currency of the company, or of its country."""
    own = str(row["currency"] or "").strip().upper()
    if own:
        return own
    pack = resolve_country_pack(services, row["country"])
    return pack.defaults.currency if pack is not None else None


async def company_rates(
    connection: Any,
    *,
    tenant_id: UUID,
    currencies: Currencies,
    services: ServiceRegistry | None,
    lock: bool = False,
) -> list[CompanyRates]:
    """Settings of every live company, oldest first.

    ``lock`` holds the rows until the transaction ends, so fetches and changed
    settings take turns. Always take it before writing any of the module's
    rows; saving a currency rate never takes it.
    """
    query = (
        "SELECT s.id, s.company, s.enabled, s.provider, s.rate_type, s.base_currency, s.status,"
        " s.latest_rate_date, s.stored_currency, s.problem, s.unquoted_currencies,"
        " c.company_name, c.currency, c.country"
        " FROM exchange_rates.rate_settings s"
        " JOIN core.company c ON c.id = s.company AND c.tenant_id = s.tenant_id"
        " WHERE s.tenant_id = $1 AND s.deleted_at IS NULL AND c.deleted_at IS NULL"
        " ORDER BY s.created_at, s.id"
    )
    if lock:
        query += " FOR UPDATE OF s"
    result: list[CompanyRates] = []
    for row in await connection.fetch(query, tenant_id):
        chosen = row["base_currency"]
        base = (
            currencies.codes.get(UUID(str(chosen)))
            if chosen is not None
            else _company_currency(row, services)
        )
        result.append(
            CompanyRates(
                settings_id=UUID(str(row["id"])),
                company_id=UUID(str(row["company"])),
                company_name=str(row["company_name"]),
                enabled=bool(row["enabled"]),
                provider=str(row["provider"]),
                rate_type=str(row["rate_type"]),
                base_currency=base if base in currencies.ids else None,
                status=str(row["status"]),
                latest_rate_date=row["latest_rate_date"],
                stored_currency=row["stored_currency"],
                problem=row["problem"],
                unquoted=frozenset(str(row["unquoted_currencies"] or "").split(", ")),
            )
        )
    return result


def rival_company(company: CompanyRates, companies: Sequence[CompanyRates]) -> CompanyRates | None:
    """The conflicting company that goes before ``company``, if there is one.

    The company that already stores rates into the shared currency keeps
    supplying it; one that joins later, because its currency was changed,
    waits. Between equals the older settings go first (``companies`` is in
    that order).
    """

    def precedence(item: CompanyRates) -> tuple[bool, int]:
        newcomer = item.stored_currency != item.base_currency
        return newcomer, order[item.settings_id]

    order = {item.settings_id: index for index, item in enumerate(companies)}
    return conflicting_company(
        company, [other for other in companies if precedence(other) < precedence(company)]
    )


def conflicting_company(
    company: CompanyRates, others: Sequence[CompanyRates]
) -> CompanyRates | None:
    """An enabled company in ``others`` that wants other rates into the same currency.

    A tenant has one rate per currency pair and day, shared by its companies,
    so companies with the same base currency must agree on the source.
    """
    for other in others:
        if (
            other.enabled
            and other.settings_id != company.settings_id
            and other.base_currency is not None
            and other.base_currency == company.base_currency
            and (other.provider, other.rate_type) != (company.provider, company.rate_type)
        ):
            return other
    return None


async def ensure_settings(
    connection: Any, *, tenant_id: UUID, services: ServiceRegistry | None
) -> int:
    """Give every company without settings its defaults, switched off."""
    rows = await connection.fetch(
        "SELECT c.id, c.currency, c.country FROM core.company c"
        " WHERE c.tenant_id = $1 AND c.deleted_at IS NULL AND NOT EXISTS ("
        "SELECT 1 FROM exchange_rates.rate_settings s"
        " WHERE s.tenant_id = c.tenant_id AND s.company = c.id AND s.deleted_at IS NULL)"
        " ORDER BY c.created_at, c.id FOR NO KEY UPDATE OF c",
        tenant_id,
    )
    for row in rows:
        await insert(
            connection,
            RATE_SETTINGS,
            {
                "name": await allocate_name(
                    connection, tenant_id=tenant_id, series=_SETTINGS_SERIES, gap_free=True
                ),
                "company": row["id"],
                "provider": default_provider(_company_currency(row, services)),
            },
            tenant_id=tenant_id,
        )
    return len(rows)
