/**
 * What one press of a button creates exists once, wherever the connection
 * breaks (issue #421): each flow goes through every {@link CUTS} in turn.
 */
import { writeFile } from "node:fs/promises";
import type { Locator, Page, Route } from "@playwright/test";
import { stubEmptyActivity } from "./activity-stubs.js";
import { stubAuth } from "./auth-stubs.js";
import { apiWithKeys, cutNext, CUTS, serve } from "./broken-connection.js";
import {
  KERNEL_FEATURES_ON,
  stubFeatureVerdicts,
  stubShellBoot,
  stubThemeMode,
} from "./fixtures.js";
import { expect, test } from "./hermetic.js";
import { signInTo } from "./order-backend.js";

type Doc = Record<string, unknown>;

function json(route: Route, body: unknown): Promise<void> {
  return route.fulfill({ contentType: "application/json", body: JSON.stringify(body) });
}

const FIELDS = [
  { name: "name", type: "data", label: "Name" },
  { name: "status", type: "data", label: "Status" },
  { name: "posting_date", type: "date", label: "Posting date" },
];

function formView(key: string): Doc {
  const children = [{ field: { id: "f_name", field: "name" } }];
  return {
    key: `${key}.form`,
    view_type: "form",
    layout: [{ section: { id: "sec", label: "Main", columns: 1 }, children }],
  };
}

/** Every entity has the same few fields, and every record is `doc` with its own id. */
async function installBackend(page: Page, doc: Doc): Promise<void> {
  await stubAuth(page);
  await page.route("**/api/v1/me", (route) =>
    json(route, { user_id: "user-1", tenant_id: "tenant-1", roles: [] }),
  );
  await page.route("**/api/v1/session/tenants", (route) =>
    json(route, [{ id: "tenant-1", name: "Acme", slug: "acme", current: true }]),
  );
  await page.route("**/api/v1/meta/**", (route) => {
    const [key = "", ...rest] = new URL(route.request().url()).pathname.split("/").slice(4);
    if (key === "navigation") return json(route, { navigation: [] });
    if (rest.length > 0) return json(route, formView(key));
    const label = key.split(".").at(-1);
    const base = { key, module: key.split(".")[0], table: key.toLowerCase(), label };
    const states = [{ name: "Approved", docstatus: 1 }];
    const workflow = { workflow: "W", state_field: "workflow_state", states, transitions: [] };
    const can = { is_submittable: true, has_attachments: true };
    const more = "workflow_state" in doc ? { workflow, ...can } : can;
    return json(route, { ...base, ...more, metadata_version: 1, fields: FIELDS, views: {} });
  });
  await page.route("**/api/v1/resource/**", (route) => {
    const [, id] = new URL(route.request().url()).pathname.split("/").slice(4);
    if (id !== undefined) return json(route, { ...doc, id, name: `Document ${id}`, version: 1 });
    const items = [{ id: "row-1", name: "Main", warehouse_name: "Main", bank_name: "Main" }];
    return json(route, { items, next_cursor: null });
  });
  await stubEmptyActivity(page);
  await stubShellBoot(page);
  await stubThemeMode(page);
  await stubFeatureVerdicts(page, [
    ...KERNEL_FEATURES_ON,
    ...["sales.invoice_sources", "invoicing.invoices", "payments.reconciliation"].map((id) => ({
      id,
      available: true,
    })),
  ]);
}

interface Flow {
  name: string;
  doc: Doc;
  start: string;
  /** Where the button sends its request, and what the API answers. */
  path: RegExp;
  answer: (id: string) => object;
  /** Up to the button that sends the request. */
  prepare: (page: Page) => Promise<Locator>;
  done: (page: Page, id: string) => Promise<void>;
}

async function inDialog(page: Page, open: string, send: string): Promise<Locator> {
  await page.getByRole("button", { name: open, exact: true }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("Warehouse").selectOption("row-1");
  return dialog.getByRole("button", { name: send, exact: true });
}

const opens = (entity: string) => (page: Page, id: string) =>
  page.waitForURL(new RegExp(`/app/${entity.replace(".", "\\.")}/${id}$`));

const LINE = {
  id: "line-1",
  line_date: "2026-02-15",
  description: "ACME transfer",
  amount: "50.00",
  currency_code: "USD",
  status: "Unmatched",
  payment_entry: null,
  matched_amount: "0",
  suggestions: [],
};

const FLOWS: Flow[] = [
  {
    name: "a sales order from a quotation",
    doc: { status: "Accepted", docstatus: 0 },
    start: "/app/sales.Quotation/q-1",
    path: /\/quotations\/q-1\/make-order$/,
    answer: (id) => ({ id, name: id }),
    prepare: (page) =>
      Promise.resolve(page.getByRole("button", { name: "Create Sales Order", exact: true })),
    done: opens("sales.SalesOrder"),
  },
  {
    name: "a delivery from a sales order",
    doc: { status: "Open", docstatus: 1 },
    start: "/app/sales.SalesOrder/so-1",
    path: /\/orders\/so-1\/make-delivery$/,
    answer: (id) => ({ id, name: id }),
    prepare: (page) => inDialog(page, "Create Delivery Note", "Create delivery note"),
    done: opens("sales.DeliveryNote"),
  },
  {
    name: "a receipt from a purchase order",
    doc: { status: "Open", docstatus: 1, workflow_state: "Approved" },
    start: "/app/purchasing.PurchaseOrder/po-1",
    path: /\/orders\/po-1\/make-receipt$/,
    answer: (id) => ({ receipt: { id, name: id }, order: { id: "po-1", name: "po-1" } }),
    prepare: (page) => inDialog(page, "Create Receipt", "Create receipt"),
    done: opens("purchasing.PurchaseReceipt"),
  },
  {
    name: "an invoice from a sales order",
    doc: { status: "Open", docstatus: 1 },
    start: "/app/sales.SalesOrder/so-1",
    path: /\/sales-orders\/so-1\/make-invoice$/,
    answer: (id) => ({ invoice: { id, name: id, version: 1 }, source: { id: "so-1" } }),
    prepare: async (page) => {
      await page.getByRole("button", { name: "Create Sales Invoice", exact: true }).click();
      await page.getByLabel("Posting date").last().fill("2026-02-10");
      return page.getByRole("button", { name: "Create invoice", exact: true });
    },
    done: opens("invoicing.SalesInvoice"),
  },
  {
    name: "a payment from a statement line",
    doc: {},
    start: "/app/payments/reconciliation",
    path: /\/statement-lines\/line-1\/create-payment$/,
    answer: (id) => ({ payment: { id, name: id, version: 1, docstatus: 0 }, line: LINE }),
    prepare: async (page) => {
      await page.getByLabel("Party").fill("ACME");
      return page.getByRole("button", { name: "Create payment", exact: true });
    },
    // A draft waits for its approval; the page links to it.
    done: (page, id) =>
      expect(page.locator(`a[href$="/payments.PaymentEntry/${id}"]`)).toBeVisible(),
  },
];

async function stubReconciliation(page: Page): Promise<void> {
  const account = { id: "row-1", bank_name: "Main", currency_code: "USD", active: true };
  const summary = {
    gl_balance: "50.00",
    statement_closing_balance: "50.00",
    difference: "0.00",
    unmatched_amount: "50.00",
    currency_code: "USD",
    places: 2,
    as_of: "2026-02-28",
    gl_available: true,
    unavailable_reason: null,
  };
  await page.route("**/api/v1/payments/reconciliation?**", (route) =>
    json(route, {
      bank_account: account,
      statement: {
        id: "stmt-1",
        name: "BST-1",
        version: 1,
        statement_date: "2026-02-28",
        currency_code: "USD",
      },
      lines: [LINE],
      payments: [],
      matched_totals: {},
      unmatched_amount: "50.00",
      summary,
    }),
  );
}

test.use({ viewport: { width: 375, height: 480 } });

for (const flow of FLOWS) {
  test(`${flow.name} is made once, wherever the connection breaks`, async ({ page }) => {
    test.slow();
    await installBackend(page, flow.doc);
    await stubReconciliation(page);
    const { api, made } = apiWithKeys(() => flow.answer(`new-${made.length + 1}`));
    await serve(page, flow.path, api);
    await signInTo(page, flow.start);

    for (const [index, cut] of CUTS.entries()) {
      await test.step(cut, async () => {
        await page.goto(flow.start);
        const send = await flow.prepare(page);
        const lost = await cutNext(page, "POST", flow.path, cut, api);
        await send.click();
        await expect(page.getByText(/not known whether this went through/)).toBeInViewport();
        await send.click();
        await flow.done(page, `new-${index + 1}`);
        lost.arrive();
        // The late request finds that it has been done.
        if (cut !== "before") expect((await lost.answer).status).toBe(201);
        expect(made).toHaveLength(index + 1);
      });
    }
  });
}

const STORAGE = "http://127.0.0.1:9/storage/new";

test("a file is attached once when the last answer of its upload gets lost", async ({
  page,
}, testInfo) => {
  await installBackend(page, {});
  const uploads: string[] = [];
  const attached = new Set<string>();
  await page.route("**/attachments/uploads", (route) => {
    const id = `file-${uploads.length + 1}`;
    uploads.push(id);
    return json(route, { id, status: "pending", upload_url: STORAGE, expires_in: 900 });
  });
  await page.route(STORAGE, (route) => route.fulfill({ status: 200 }));
  const item = (id: string): Doc => ({
    ...{ id, filename: "photo.pdf", content_type: "application/pdf", size: 3 },
    ...{ status: "attached", attached_at: "2026-02-15T10:00:00Z", download_url: `/storage/${id}` },
  });
  const finalize = /\/attachments\/[^/]+\/finalize$/;
  const api = (request: Request): Promise<Response> => {
    const id = new URL(request.url).pathname.split("/").at(-2) ?? "";
    attached.add(id);
    return Promise.resolve(Response.json(item(id)));
  };
  await serve(page, finalize, api);
  await page.route(/\/attachments\/file-\d+$/, (route) =>
    json(route, item(route.request().url().split("/").at(-1) ?? "")),
  );
  await page.route(/\/q-1\/attachments(\?.*)?$/, (route) =>
    json(route, { items: [...attached].map(item) }),
  );
  await signInTo(page, "/app/sales.Quotation/q-1");

  const files = page.locator('[aria-label="Attachments"]');
  // A file on disk stays the same file when it is picked again.
  const file = testInfo.outputPath("photo.pdf");
  await writeFile(file, "pdf");
  for (const [index, cut] of CUTS.entries()) {
    await test.step(cut, async () => {
      await page.goto("/app/sales.Quotation/q-1");
      const lost = await cutNext(page, "POST", finalize, cut, api);
      await files.locator("input[type=file]").setInputFiles(file);
      await expect(files.getByText(/Upload failed/)).toBeVisible();
      await files.locator("input[type=file]").setInputFiles(file);
      await expect(files.getByRole("link", { name: "Download photo.pdf" })).toHaveCount(index + 1);
      lost.arrive();
      expect(uploads).toHaveLength(index + 1);
      expect(attached.size).toBe(index + 1);
    });
  }
});
