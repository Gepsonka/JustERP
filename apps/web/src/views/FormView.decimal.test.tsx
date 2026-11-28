import { http, HttpResponse } from "msw";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { getApi } from "../app/api.js";
import { useUiStore, type CompiledView, type EntityMeta } from "@justerp/engine";
import { server } from "../test/msw/server.js";
import { fakeBackend } from "../test/msw/handlers.js";
import { renderWithProviders } from "../test/render.js";
import { FormView } from "./FormView.js";

// Realtime channel stub: view tests stay on the unit side.
vi.mock("../app/supabaseClient.js", () => {
  function stubChannel() {
    const channel = {
      on: () => channel,
      subscribe: () => channel,
      unsubscribe: () => undefined,
    };
    return channel;
  }
  return { getSupabase: () => ({ channel: () => stubChannel() }) };
});

const ENTITY = "test.Order";

const orderMeta: EntityMeta = {
  key: ENTITY,
  module: "test",
  table: "test.order",
  label: "Order",
  title_field: "name",
  search_fields: ["name"],
  metadata_version: 1,
  fields: [
    { name: "name", type: "data", label: "Name" },
    { name: "subtotal", type: "decimal", label: "Subtotal" },
    {
      name: "grand_total",
      type: "currency",
      label: "Grand total",
      options: { currency: "USD" },
    },
    { name: "tax_rate", type: "percent", label: "Tax rate" },
    { name: "qty", type: "quantity", label: "Qty", required: true },
  ],
  views: {},
};

const orderFormView: CompiledView = {
  key: `${ENTITY}.form`,
  view_type: "form",
  layout: [
    {
      section: { id: "sec_main", label: "Main" },
      children: [
        { field: { id: "f_name", field: "name" } },
        { field: { id: "f_subtotal", field: "subtotal" } },
        { field: { id: "f_grand", field: "grand_total" } },
        { field: { id: "f_tax", field: "tax_rate" } },
        { field: { id: "f_qty", field: "qty" } },
      ],
    },
  ],
};

const orderRecords: Record<string, unknown>[] = [
  {
    id: "o-1",
    name: "ORD-00001",
    subtotal: "39.98",
    grand_total: "42.98",
    tax_rate: "7.5",
    qty: "2",
    version: 1,
  },
];

function useOrderBackend(records: Record<string, unknown>[] = orderRecords) {
  server.use(
    ...fakeBackend(ENTITY, {
      meta: orderMeta,
      formView: orderFormView,
      listView: orderFormView,
      records,
    }),
  );
}

function ToastProbe() {
  const toasts = useUiStore((state) => state.toasts);
  return (
    <>
      {toasts.map((toast) => (
        <p key={toast.id}>{toast.title}</p>
      ))}
    </>
  );
}

describe("<FormView> decimals (issue #286)", () => {
  it("edits a document with decimal strings and PATCHes exact strings", async () => {
    useOrderBackend();
    const bodies: unknown[] = [];
    server.events.on("request:start", ({ request }) => {
      const url = new URL(request.url);
      if (request.method === "PATCH" && url.pathname.startsWith("/api/v1/resource")) {
        void request
          .clone()
          .json()
          .then((body: unknown) => {
            bodies.push(body);
          })
          .catch(() => undefined);
      }
    });
    const user = userEvent.setup();
    renderWithProviders(
      <>
        <FormView entity={ENTITY} documentId="o-1" />
        <ToastProbe />
      </>,
    );

    // The API string form renders grouped, not raw.
    const subtotal = (await screen.findByLabelText(/Subtotal/)) as HTMLInputElement;
    expect(subtotal.value).toBe("39.98");
    expect(await screen.findByLabelText(/Grand total/)).toHaveValue("$42.98");
    expect(await screen.findByLabelText(/Qty/)).toHaveValue("2");

    await user.clear(subtotal);
    await user.type(subtotal, "49.99");
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText("Saved")).toBeInTheDocument();
    await waitFor(() => {
      expect(bodies).toHaveLength(1);
    });
    const body = bodies[0] as Record<string, unknown>;
    // Exact decimal strings travel back — never JS floats.
    expect(body["subtotal"]).toBe("49.99");
    expect(typeof body["subtotal"]).toBe("string");
    expect(body["version"]).toBe(1);

    // The saved document round-trips unchanged through the mock.
    const page = await getApi().listDocuments(ENTITY);
    const saved = page.items.find((item) => item["id"] === "o-1");
    expect(saved?.["subtotal"]).toBe("49.99");
    expect(saved?.["grand_total"]).toBe("42.98");
  });

  it("creates a document with decimals and POSTs exact strings", async () => {
    useOrderBackend();
    const bodies: unknown[] = [];
    server.events.on("request:start", ({ request }) => {
      const url = new URL(request.url);
      if (request.method === "POST" && url.pathname === `/api/v1/resource/${ENTITY}`) {
        void request
          .clone()
          .json()
          .then((body: unknown) => {
            bodies.push(body);
          })
          .catch(() => undefined);
      }
    });
    const user = userEvent.setup();
    renderWithProviders(
      <>
        <FormView entity={ENTITY} documentId={null} />
        <ToastProbe />
      </>,
    );

    await user.type(await screen.findByLabelText(/Qty/), "12345678901234567890.12");
    await user.type(screen.getByLabelText(/Subtotal/), "19.99");
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText("Saved")).toBeInTheDocument();
    await waitFor(() => {
      expect(bodies).toHaveLength(1);
    });
    const body = bodies[0] as Record<string, unknown>;
    expect(body["qty"]).toBe("12345678901234567890.12");
    expect(body["subtotal"]).toBe("19.99");
  });

  it("rejects malformed decimals without blocking the form", async () => {
    useOrderBackend();
    const user = userEvent.setup();
    renderWithProviders(<FormView entity={ENTITY} documentId={null} />);

    await user.type(await screen.findByLabelText(/Qty/), "2");
    await user.type(screen.getByLabelText(/Subtotal/), "abc");
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText("Enter a valid number")).toBeInTheDocument();
  });

  it("keeps decimal child-table rows as exact strings", async () => {
    const lineMeta: EntityMeta = {
      ...orderMeta,
      key: "test.Invoice",
      label: "Invoice",
      fields: [
        { name: "title", type: "data", label: "Title", required: true },
        {
          name: "lines",
          type: "table",
          label: "Lines",
          options: {
            fields: [
              { name: "item", type: "data", label: "Item", required: true },
              { name: "qty", type: "quantity", label: "Qty", required: true },
              { name: "rate", type: "decimal", label: "Rate" },
            ],
          },
        },
      ],
    };
    const lineView: CompiledView = {
      key: "test.Invoice.form",
      view_type: "form",
      layout: [
        {
          section: { id: "sec_main", label: "Main" },
          children: [
            { field: { id: "f_title", field: "title" } },
            { field: { id: "f_lines", field: "lines" } },
          ],
        },
      ],
    };
    const lineEntity = "test.Invoice";
    server.use(
      ...fakeBackend(lineEntity, {
        meta: lineMeta,
        formView: lineView,
        listView: lineView,
        records: [
          {
            id: "i-1",
            title: "INV-00001",
            lines: [{ item: "Bolt", qty: "2", rate: "19.99" }],
            version: 1,
          },
        ],
      }),
    );
    const bodies: unknown[] = [];
    server.events.on("request:start", ({ request }) => {
      const url = new URL(request.url);
      if (request.method === "PATCH" && url.pathname.includes(lineEntity)) {
        void request
          .clone()
          .json()
          .then((body: unknown) => {
            bodies.push(body);
          })
          .catch(() => undefined);
      }
    });
    // Silence the order entity handlers from other tests in this file.
    server.use(
      http.get(`/api/v1/meta/${lineEntity}`, () =>
        HttpResponse.json(lineMeta, { headers: { ETag: '"2:def"' } }),
      ),
    );
    const user = userEvent.setup();
    renderWithProviders(
      <>
        <FormView entity={lineEntity} documentId="i-1" />
        <ToastProbe />
      </>,
    );

    expect(await screen.findByLabelText("Qty row 1")).toHaveValue("2");
    expect(screen.getByLabelText("Rate row 1")).toHaveValue("19.99");
    await user.type(await screen.findByLabelText(/Title/), "!");
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText("Saved")).toBeInTheDocument();
    await waitFor(() => {
      expect(bodies).toHaveLength(1);
    });
    const body = bodies[0] as Record<string, unknown>;
    const lines = body["lines"] as Record<string, unknown>[];
    expect(lines[0]?.["qty"]).toBe("2");
    expect(lines[0]?.["rate"]).toBe("19.99");
  });
});

describe("<FormView> app-locale number parsing", () => {
  it("parses Hungarian input even when the browser locale is not Hungarian", async () => {
    useOrderBackend();
    let body: Record<string, unknown> | null = null;
    server.use(
      http.post(`/api/v1/resource/${ENTITY}`, async ({ request }) => {
        body = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json(
          { id: "o-2", name: "ORD-00002", version: 1, ...body },
          { status: 201 },
        );
      }),
    );
    const user = userEvent.setup();
    renderWithProviders(<FormView entity={ENTITY} documentId={null} />, { language: "hu" });

    await user.type(await screen.findByLabelText(/Qty/), "2");
    const subtotal = screen.getByLabelText(/Subtotal/);
    await user.type(subtotal, "1234,56");
    await user.tab();
    expect(subtotal).toHaveValue("1\u00a0234,56");
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(body).not.toBeNull());
    expect(body?.["subtotal"]).toBe("1234.56");
  });

  it("keeps English parsing when the app language is English", async () => {
    useOrderBackend();
    const user = userEvent.setup();
    renderWithProviders(<FormView entity={ENTITY} documentId={null} />, { language: "en" });
    await user.type(await screen.findByLabelText(/Qty/), "2");
    const subtotal = screen.getByLabelText(/Subtotal/);
    await user.type(subtotal, "1234.56");
    await user.tab();
    expect(subtotal).toHaveValue("1,234.56");
  });
});
