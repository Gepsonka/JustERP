"""Default chart of accounts seeded on first enable (issue #59).

A compact standard chart: five root groups (one per ``root_type``) with
a handful of leaf accounts each. Codes are stable business keys tenants
can rename or extend — seeding is idempotent (existing codes are left
alone) and tenant-editable afterwards. ``account_type`` marks the
operational role (bank, cash, receivable, …); everything else is `none`.
"""

from __future__ import annotations

from typing import Final

__all__ = ["DEFAULT_CHART"]

#: (code, name, root_type, account_type, is_group, parent_code).
DEFAULT_CHART: Final = (
    ("1000", "Assets", "Asset", "none", True, None),
    ("1100", "Cash in Hand", "Asset", "cash", False, "1000"),
    ("1110", "Current Account", "Asset", "bank", False, "1000"),
    ("1200", "Accounts Receivable", "Asset", "receivable", False, "1000"),
    ("1300", "Stock in Hand", "Asset", "stock", False, "1000"),
    ("1400", "Fixed Assets", "Asset", "fixed_asset", True, "1000"),
    ("1410", "Office Equipment", "Asset", "fixed_asset", False, "1400"),
    ("1500", "Tax Paid", "Asset", "tax", False, "1000"),
    ("2000", "Liabilities", "Liability", "none", True, None),
    ("2100", "Accounts Payable", "Liability", "payable", False, "2000"),
    ("2200", "Tax Payable", "Liability", "tax", False, "2000"),
    ("3000", "Equity", "Equity", "none", True, None),
    ("3100", "Share Capital", "Equity", "none", False, "3000"),
    ("3200", "Retained Earnings", "Equity", "none", False, "3000"),
    ("4000", "Income", "Income", "none", True, None),
    ("4100", "Sales Income", "Income", "none", False, "4000"),
    ("5000", "Expenses", "Expense", "none", True, None),
    ("5100", "Cost of Goods Sold", "Expense", "none", False, "5000"),
    ("5200", "Office Expenses", "Expense", "none", False, "5000"),
    ("5300", "Depreciation", "Expense", "depreciation", False, "5000"),
    ("5400", "Exchange Gain/Loss", "Expense", "none", False, "5000"),
)
