import type { Page, Route } from "@playwright/test";
import { stubEmptyActivity } from "./activity-stubs.js";
import { stubAuth } from "./auth-stubs.js";
import { KERNEL_FEATURES_ON, stubFeatureVerdicts, stubFrontendModulesEmpty } from "./fixtures.js";
import { expect, test } from "./hermetic.js";

const SALES_INVOICE = "invoicing.SalesInvoice";
const PURCHASE_INVOICE = "invoicing.PurchaseInvoice";

interface SourceCase {
  name: string;
  entity: string;
  documentId: string;
  documentName: string;
  action: string;
  route: string;
  invoiceEntity: string;
  invoiceId: string;
  invoiceName: string;
  party: string;
}

const CASES: SourceCase[] = [
  {
    name: "sales order",
    entity: "sales.SalesOrder",
    documentId: "so-1",
    documentName: "SAL-ORD-00001",
    action: "Create Sales Invoice",
    route: "/api/v1/invoicing/sales-orders/so-1/make-invoice",
    invoiceEntity: SALES_INVOICE,
    invoiceId: "inv-so",
    invoiceName: "SINV-2026-00001",
    party: "customer",
  },
  {
    name: "delivery note",
    entity: "sales.DeliveryNote",
    documentId: "dn-1",
    documentName: "SAL-DN-00001",
    action: "Create Sales Invoice",
    route: "/api/v1/invoicing/delivery-notes/dn-1/make-invoice",
    invoiceEntity: SALES_INVOICE,
    invoiceId: "inv-dn",
    invoiceName: "SINV-2026-00002",
    party: "customer",
  },
  {
    name: "purchase order",
    entity: "purchasing.PurchaseOrder",
    documentId: "po-1",
    documentName: "PUR-ORD-00001",
    action: "Create Purchase Invoice",
    route: "/api/v1/invoicing/purchase-orders/po-1/make-invoice",
    invoiceEntity: PURCHASE_INVOICE,
    invoiceId: "inv-po",
    invoiceName: "PINV-2026-00001",
    party: "supplier",
  },
  {
    name: "purchase receipt",
    entity: "purchasing.PurchaseReceipt",
    documentId: "pr-1",
    documentName: "PUR-RCT-00001",
    action: "Create Purchase Invoice",
    route: "/api/v1/invoicing/purchase-receipts/pr-1/make-invoice",
    invoiceEntity: PURCHASE_INVOICE,
    invoiceId: "inv-pr",
    invoiceName: "PINV-2026-00002",
    party: "supplier",
  },
];

function sourceMeta(item: SourceCase): Record<string, unknown> {
  return {
    key: item.entity,
    module: item.entity.split(".")[0],
    table: item.entity.toLowerCase(),
    label: item.name,
    submittable: true,
    title_field: "name",
    metadata_version: 1,
    fields: [
      { name: "name", type: "data", label: "Name" },
      { name: item.party, type: "data", label: "Party" },
      { name: "posting_date", type: "date", label: "Posting date" },
      { name: "status", type: "select", label: "Status", options: { choices: ["Open"] } },
    ],
    views: {},
  };
}

function invoiceMeta(entity: string): Record<string, unknown> {
  return {
    key: entity,
    module: "invoicing",
    table: entity === SALES_INVOICE ? "invoicing.sales_invoice" : "invoicing.purchase_invoice",
    label: "Invoice",
    submittable: true,
    title_field: "name",
    metadata_version: 1,
    fields: [
      { name: "name", type: "data", label: "Name" },
      { name: "customer", type: "data", label: "Customer" },
      { name: "supplier", type: "data", label: "Supplier" },
      { name: "posting_date", type: "date", label: "Posting date" },
      { name: "status", type: "select", label: "Status", options: { choices: ["Draft"] } },
    ],
    views: {},
  };
}

const formView = (key: string): Record<string, unknown> => ({
  key,
  view_type: "form",
  layout: [
    {
      tab: { id: "tab_details", label: "Details" },
      children: [
        {
          section: { id: "sec_main", label: "Main", columns: 2 },
          children: [{ field: { id: "f_name", field: "name" } }],
        },
      ],
    },
  ],
});

function json(route: Route, status: number, body: unknown): Promise<void> {
  return route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

function sourceDoc(item: SourceCase): Record<string, unknown> {
  return {
    id: item.documentId,
    name: item.documentName,
    docstatus: 1,
    [item.party]: "ACME",
    posting_date: "2026-02-01",
    status: "Open",
    version: 3,
  };
}

function invoiceDoc(item: SourceCase): Record<string, unknown> {
  return {
    id: item.invoiceId,
    name: item.invoiceName,
    docstatus: 0,
    customer: "ACME",
    supplier: "ACME",
    posting_date: "2026-02-10",
    status: "Draft",
    version: 1,
  };
}

async function installBackend(page: Page, current: SourceCase): Promise<void> {
  await stubAuth(page);
  await page.route("**/api/v1/me", async (route) =>
    json(route, 200, { user_id: "user-1", tenant_id: "tenant-1" }),
  );
  await page.route("**/api/v1/session/tenants", async (route) =>
    json(route, 200, [{ id: "tenant-1", name: "Acme", slug: "acme", current: true }]),
  );
  await page.route("**/api/v1/shares**", async (route) => json(route, 200, []));
  await page.route("**/api/v1/meta/**", async (route) => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith("/meta/navigation")) {
      return json(route, 200, {
        navigation: CASES.map((item) => ({
          section: "Module",
          label: item.name,
          entity: item.entity,
        })),
      });
    }
    if (url.pathname.endsWith("/views/form")) {
      const key = url.pathname.split("/meta/")[1]?.replace("/views/form", "") ?? "";
      return json(route, 200, formView(`${key}.form`));
    }
    const key = url.pathname.split("/meta/")[1] ?? "";
    if (key === current.entity) return json(route, 200, sourceMeta(current));
    return json(route, 200, invoiceMeta(key));
  });
  await stubFrontendModulesEmpty(page);

  // Generic fallback first: later registrations win for specific paths.
  await page.route("**/api/v1/resource/**", async (route) =>
    json(route, 200, { items: [], next_cursor: null }),
  );
  for (const item of CASES) {
    await page.route(`**/api/v1/resource/${item.entity}/${item.documentId}`, async (route) =>
      json(route, 200, sourceDoc(item)),
    );
    await page.route(`**/api/v1/resource/${item.invoiceEntity}/${item.invoiceId}`, async (route) =>
      json(route, 200, invoiceDoc(item)),
    );
    await page.route(`**${item.route}`, async (route) =>
      json(route, 201, {
        invoice: { id: item.invoiceId, name: item.invoiceName, version: 1 },
        source: { id: item.documentId, name: item.documentName, version: 3 },
      }),
    );
  }
  await page.route("**/api/v1/invoicing/sales-invoices/*/hints", async (route) =>
    json(route, 200, {
      hints: [
        { code: "invoicing.hint.tax_number", params: { number: "12345676-2-41" } },
        { code: "invoicing.hint.no_address", params: {} },
      ],
    }),
  );
  await stubEmptyActivity(page);
  await stubFeatureVerdicts(page, [
    ...KERNEL_FEATURES_ON,
    { id: "sales.invoice_sources", available: true, provider: "sales" },
    { id: "purchasing.invoice_sources", available: true, provider: "purchasing" },
    { id: "invoicing.invoices", available: true, provider: "invoicing" },
  ]);
}

async function signIn(page: Page): Promise<void> {
  await page.goto("/login");
  await page.getByLabel(/email/i).fill("test@example.com");
  await page.getByLabel(/password/i).fill("secret");
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.waitForURL(/\/app\//);
}

test.describe("invoice from a source document", () => {
  test.use({ viewport: { width: 1280, height: 900 } });

  for (const item of CASES) {
    test(`creates an invoice from a ${item.name}`, async ({ page }) => {
      await installBackend(page, item);
      await signIn(page);
      await page.goto(`/app/${item.entity}/${item.documentId}`);

      await page.getByRole("button", { name: item.action }).click();
      await expect(page.getByRole("dialog")).toBeVisible();
      await page.getByLabel("Posting date").fill("2026-02-10");
      await page.getByRole("button", { name: "Create invoice" }).click();

      await page.waitForURL(new RegExp(`/app/${item.invoiceEntity}/${item.invoiceId}$`));
      await expect(page.getByRole("heading", { name: item.invoiceName })).toBeVisible();
      // Only a sales invoice says what it still lacks about the customer.
      const hint = page.getByText("The customer has the tax number 12345676-2-41");
      await expect(hint).toHaveCount(item.invoiceEntity === SALES_INVOICE ? 1 : 0);
    });
  }
});
