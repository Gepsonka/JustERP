/** Money assertions for the live specs (kept free of Playwright imports so unit tests can load it). */

/**
 * A money input's display value: exactly `amount` (grouped, with the
 * currency decimals) plus an optional currency symbol before or after it,
 * as locale-aware formatting renders it (`$127.50`, `127,50 Ft`, ...). The
 * number itself must match exactly.
 */
export function moneyValue(amount: string): RegExp {
  const escaped = amount.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return new RegExp(`^[^\\d-]*${escaped}[^\\d]*$`);
}
