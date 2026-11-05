import { callModuleRoute } from "@justerp/engine";

/** A document pointer from a flow-action response (id + naming-series name). */
export interface MadeDocument {
  id: string;
  name: string;
}

/** One warehouse option for the delivery dialog. */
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

/**
 * Convert an Accepted quotation to a Sales Order
 * (`POST /api/v1/sales/quotations/{id}/make-order`). The order starts as
 * a draft with server-computed totals; reconverting is a 409 pointing at
 * the existing order.
 */
export async function makeOrder(quotationId: string): Promise<MadeDocument> {
  return callModuleRoute<MadeDocument>(
    `/api/v1/sales/quotations/${encodeURIComponent(quotationId)}/make-order`,
    { method: "POST", body: JSON.stringify({}) },
  );
}

/** One requested shipment: a sales order line plus a partial quantity. */
export interface DeliveryLineRequest {
  sales_order_line: string;
  qty: string;
}

/**
 * Create a Delivery Note draft for the order's undelivered quantities
 * (`POST /api/v1/sales/orders/{id}/make-delivery`). Omit `lines` to ship
 * everything still undelivered; pass explicit lines for a partial
 * shipment. A fully delivered order is a 409, not an empty note.
 */
export async function makeDelivery(
  orderId: string,
  body: { warehouse: string; lines?: DeliveryLineRequest[] },
): Promise<MadeDocument> {
  return callModuleRoute<MadeDocument>(
    `/api/v1/sales/orders/${encodeURIComponent(orderId)}/make-delivery`,
    { method: "POST", body: JSON.stringify(body) },
  );
}

/** Warehouses the shipment may leave from (generic resource list). */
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
