import type { CompiledView, EntityMeta } from "@justerp/engine";

/**
 * A document with child rows and totals (`test.Order`) plus the item its
 * rows link to: neutral stand-ins for orders and invoices, shared by the
 * component tests and the phone e2e flow.
 */
export const ORDER = "test.Order";
export const ITEM = "test.Item";

export const orderMeta: EntityMeta = {
  key: ORDER,
  module: "test",
  table: "test.order",
  label: "Order",
  title_field: "name",
  search_fields: ["name"],
  metadata_version: 1,
  fields: [
    { name: "reference", type: "data", label: "Reference", in_list_view: true, in_filter: true },
    { name: "main_item", type: "link", label: "Main item", target: ITEM, in_list_view: true },
    { name: "order_date", type: "date", label: "Order date", in_list_view: true },
    {
      name: "kind",
      type: "select",
      label: "Kind",
      in_list_view: true,
      in_filter: true,
      options: { choices: ["Retail", "Wholesale"] },
    },
    {
      name: "status",
      type: "select",
      label: "Status",
      in_list_view: true,
      in_filter: true,
      options: { choices: ["Draft", "Completed"] },
    },
    { name: "currency_code", type: "data", label: "Currency" },
    {
      name: "lines",
      type: "table",
      label: "Lines",
      target: "test.OrderLine",
      options: {
        fields: [
          { name: "amount", type: "currency", label: "Amount" },
          { name: "item", type: "link", label: "Item", required: true, target: ITEM },
          { name: "qty", type: "quantity", label: "Quantity", required: true },
        ],
      },
    },
    { name: "tax_total", type: "currency", label: "Tax total" },
    { name: "grand_total", type: "currency", label: "Grand total", in_list_view: true },
  ],
  views: {},
};

export const orderFormView: CompiledView = {
  key: `${ORDER}.form`,
  view_type: "form",
  layout: [
    {
      section: { id: "sec_main", label: "Main" },
      children: [
        { field: { id: "f_reference", field: "reference" } },
        { field: { id: "f_date", field: "order_date" } },
        { field: { id: "f_currency", field: "currency_code" } },
      ],
    },
    {
      section: { id: "sec_lines", label: "Lines" },
      children: [{ field: { id: "f_lines", field: "lines" } }],
    },
    {
      section: { id: "sec_totals", label: "Totals" },
      children: [
        { field: { id: "f_tax", field: "tax_total" } },
        { field: { id: "f_total", field: "grand_total" } },
      ],
    },
  ],
};

export const itemMeta: EntityMeta = {
  key: ITEM,
  module: "test",
  table: "test.item",
  label: "Item",
  title_field: "item_name",
  search_fields: ["item_name"],
  metadata_version: 1,
  fields: [{ name: "item_name", type: "data", label: "Item name", in_list_view: true }],
  views: {},
};

export const itemRecords: Record<string, unknown>[] = [
  { id: "item-bolt", name: "ITEM-1", item_name: "Bolt M8", version: 1 },
  { id: "item-nut", name: "ITEM-2", item_name: "Nut M8", version: 1 },
];

export const orderRecords: Record<string, unknown>[] = [
  {
    id: "order-1",
    name: "ORD-0001",
    reference: "Spring",
    main_item: "item-bolt",
    order_date: "2026-03-01",
    kind: "Retail",
    status: "Draft",
    currency_code: "USD",
    lines: [
      { id: "line-1", item: "item-bolt", qty: "4", amount: "19.90" },
      { id: "line-2", item: "item-nut", qty: "10", amount: "5.00" },
    ],
    tax_total: "2.00",
    grand_total: "1026.90",
    version: 1,
  },
  {
    id: "order-2",
    name: "ORD-0002",
    reference: "Autumn",
    main_item: "item-nut",
    order_date: "2026-09-01",
    kind: "Wholesale",
    status: "Completed",
    currency_code: "USD",
    lines: [],
    tax_total: "0.00",
    grand_total: "50.00",
    version: 1,
  },
];
