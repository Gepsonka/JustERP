import { callModuleRoute } from "@justerp/engine";

/** A document pointer from a flow-action response (id + naming-series name). */
export interface MadeRef {
  id: string;
  name: string;
  version: number;
}

/** One warehouse option for the receipt dialog. */
export interface WarehouseOption {
  id: string;
  label: string;
}

interface WarehouseRow {
  id?: unknown;
  warehouse_name?: unknown;
  name?: unknown;
}

interface WarehouseListResponse {
  items?: unknown;
}

function rowLabel(row: WarehouseRow, fallback: string): string {
  if (typeof row.warehouse_name === "string" && row.warehouse_name.length > 0) {
    return row.warehouse_name;
  }
  if (typeof row.name === "string" && row.name.length > 0) return row.name;
  return fallback;
}

/** One requested receipt quantity, against one purchase order line. */
export interface ReceiptLineRequest {
  purchase_order_line: string;
  qty: string;
}

/**
 * Draft a Purchase Receipt for the order's open quantities
 * (`POST /api/v1/purchasing/orders/{id}/make-receipt`). Omit `lines` to
 * receive everything still open; pass explicit lines for a partial
 * receipt. The warehouse is required: orders carry no warehouse, so the
 * call names where the goods land. A fully received order is a 409, not
 * an empty receipt.
 */
export async function makeReceipt(
  orderId: string,
  body: { warehouse: string; lines?: ReceiptLineRequest[] },
): Promise<{ receipt: MadeRef; order: MadeRef }> {
  return callModuleRoute<{ receipt: MadeRef; order: MadeRef }>(
    `/api/v1/purchasing/orders/${encodeURIComponent(orderId)}/make-receipt`,
    { method: "POST", body: JSON.stringify(body) },
  );
}

/** The supplier's other recent orders, so an approver notices a split purchase. */
export interface RelatedOrders {
  /** `null` when the reader may not see the supplier. */
  count: number | null;
  /** More orders exist than were counted. */
  more: boolean;
  /** Their approval values together, in `currency` (the base currency); `null` when unknown. */
  total: string | null;
  currency: string;
  days: number;
}

/** `GET /api/v1/purchasing/orders/{id}/related`. */
export async function relatedOrders(orderId: string): Promise<RelatedOrders> {
  return callModuleRoute<RelatedOrders>(
    `/api/v1/purchasing/orders/${encodeURIComponent(orderId)}/related`,
  );
}

/** Warehouses the receipt may land in (generic resource list). */
export async function listWarehouses(): Promise<WarehouseOption[]> {
  const response = await callModuleRoute<WarehouseListResponse>(
    "/api/v1/resource/inventory.Warehouse?limit=200",
  );
  const items = Array.isArray(response.items) ? response.items : [];
  const options: WarehouseOption[] = [];
  for (const item of items) {
    if (typeof item !== "object" || item === null) continue;
    const row = item as WarehouseRow;
    if (typeof row.id !== "string" || row.id.length === 0) continue;
    options.push({ id: row.id, label: rowLabel(row, row.id) });
  }
  return options;
}
