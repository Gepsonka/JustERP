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

/** Other open orders to one supplier, so an approver notices a split purchase. */
export interface RelatedOrders {
  count: number;
  /** More orders exist than were read. */
  more: boolean;
  /** Their approval values together, in cents of the base currency. */
  cents: number;
}

/**
 * The supplier's other orders created since `since`, cancelled and rejected
 * ones left out. By creation, not by the order date, which the buyer chooses.
 */
export async function relatedOrders(
  orderId: string,
  supplier: string,
  since: Date,
): Promise<RelatedOrders> {
  const filters = {
    and: [
      { field: "supplier", op: "=", value: supplier },
      { field: "id", op: "!=", value: orderId },
      { field: "docstatus", op: "!=", value: 2 },
      { field: "workflow_state", op: "!=", value: "Rejected" },
      { field: "created_at", op: ">=", value: since.toISOString() },
    ],
  };
  const query = new URLSearchParams({
    filters: JSON.stringify(filters),
    fields: "approval_cents",
    limit: "100",
  });
  const page = await callModuleRoute<{
    items: { approval_cents: number | null }[];
    next_cursor: string | null;
  }>(`/api/v1/resource/purchasing.PurchaseOrder?${query.toString()}`);
  return {
    count: page.items.length,
    more: page.next_cursor !== null,
    cents: page.items.reduce((sum, item) => sum + (item.approval_cents ?? 0), 0),
  };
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
