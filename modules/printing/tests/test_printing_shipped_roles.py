"""Every shipped role that works with a document may print it (issue #535).

Reads the metadata of all modules, so a new module cannot forget the right.
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Any, Final

import yaml
from erp_core.definitions.loader import load_definitions, module_folders

_MODULES: Final = Path(__file__).resolve().parents[2]
#: Rights that make somebody work with a document, not only look at it.
_WORK: Final = {"create", "write", "submit", "cancel"}

#: Record types nobody prints one by one, with the reason.
NOT_PRINTED: Final = {
    "exchange_rates.RateFetch": "The log of a background job, read on the screen.",
    "exchange_rates.RateSettings": "Settings, changed on the screen.",
    "payments.BankAccount": "A setting: which ledger account a bank account belongs to.",
    "payments.BankStatement": "Imported from the bank, which issues the statement itself.",
    "payments.BankStatementLine": "A line of an imported statement, matched on the screen.",
    "reporting.Dashboard": "Shown on the screen; its figures leave as an export.",
    "reporting.Report": "Shown on the screen; its figures leave as an export.",
}

#: Roles that read a printable type and may not print it, with the reason.
READS_ONLY: Final = {
    ("Accounts User", "accounting.Account"): "Looks up accounts; managers keep the chart.",
    ("Accounts User", "accounting.FiscalPeriod"): "Looks up periods; managers close them.",
    ("Accounts User", "accounting.FiscalYear"): "Looks up years; managers open and close them.",
    ("All", "labels.LabelStock"): "Picks a sheet to print labels on; the sheet is a setting.",
    ("All", "masterdata.Country"): "Picks from the list; administrators keep it.",
    ("All", "masterdata.Currency"): "Picks from the list; administrators keep it.",
    ("All", "masterdata.CurrencyRate"): "Looks up rates; administrators keep them.",
    ("All", "masterdata.Uom"): "Picks from the list; administrators keep it.",
    ("All", "masterdata.UomConversion"): "Looks up factors; administrators keep them.",
    ("Bank Reconciliation", "payments.PaymentEntry"): "Checks payments against the bank statement.",
    (
        "Director",
        "purchasing.PurchaseReceipt",
    ): "Checks what arrived, like an auditor.",
    ("Director", "purchasing.Supplier"): "Checks who sells, like an auditor.",
    ("Purchase Manager", "labels.LabelStock"): "Picks a sheet to print labels on.",
    ("Purchase User", "labels.LabelStock"): "Picks a sheet to print labels on.",
    ("Sales Manager", "labels.LabelStock"): "Picks a sheet to print labels on.",
    ("Sales User", "labels.LabelStock"): "Picks a sheet to print labels on.",
    ("Stock User", "inventory.Warehouse"): "Picks a warehouse; managers keep them.",
    ("Stock User", "labels.LabelStock"): "Picks a sheet to print labels on.",
    ("Stock User", "sales.ItemPrice"): "Looks up prices; the sales team quotes them.",
    ("Stock User", "sales.Quotation"): "Looks at what is coming; the sales team sends it.",
    ("Stock User", "sales.SalesOrder"): "Delivers it, and prints the delivery note for that.",
}


def _load(path: Path) -> Any:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _entities() -> dict[str, dict[str, Any]]:
    found = [
        shipped.definition.to_json()
        for manifest in _MODULES.glob("*/module.yaml")
        for shipped in load_definitions(
            module_folders(manifest.parent.name, manifest.parent)
        ).entities
    ]
    return {f"{entity['module']}.{entity['entity']}": entity for entity in found}


def _rights() -> dict[tuple[str, str], set[str]]:
    """By role and record type; what a role may do with its own documents counts."""
    rights: dict[tuple[str, str], set[str]] = defaultdict(set)
    for path in _MODULES.glob("*/metadata/permissions.yaml"):
        module = path.parents[1].name
        for item in _load(path)["permissions"]:
            entity = item["entity"] if "." in item["entity"] else f"{module}.{item['entity']}"
            if not item.get("permlevel"):
                granted = {name for name, value in item.items() if value is True}
                rights[item["role"], entity] |= granted
    return rights


def _printable() -> set[str]:
    """Record types of their own that somebody works with, not the administrator alone."""
    entities = _entities()
    worked_with = {
        entity
        for (role, entity), rights in _rights().items()
        if role != "Tenant Admin" and rights & _WORK
    }
    return {
        entity
        for entity in worked_with
        if entity in entities
        and not entities[entity].get("is_child")
        and not entities[entity].get("singleton")
    }


def test_who_works_with_a_document_may_print_it() -> None:
    printable = _printable()
    assert {"invoicing.SalesInvoice", "purchasing.PurchaseOrder", "crm.Customer"} <= printable
    missing = {
        f"{role} may {', '.join(sorted(rights & _WORK))} {entity} but not print it"
        for (role, entity), rights in _rights().items()
        if entity in printable - set(NOT_PRINTED) and rights & _WORK and "print" not in rights
    }
    assert not missing, "\n".join(sorted(missing))


def test_who_only_reads_a_document_prints_it_or_has_a_reason_not_to() -> None:
    printable = _printable() - set(NOT_PRINTED)
    lacking = {
        key
        for key, rights in _rights().items()
        if key[1] in printable and "read" in rights and not rights & _WORK and "print" not in rights
    }
    assert lacking == set(READS_ONLY)


def test_no_exception_is_left_over() -> None:
    assert set(NOT_PRINTED) <= _printable()
    # The administrator holds every right on every type.
    printed = {
        entity
        for (role, entity), rights in _rights().items()
        if role != "Tenant Admin" and "print" in rights
    }
    assert not printed & set(NOT_PRINTED)
