import { http, HttpResponse } from "msw";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { getApi } from "../app/api.js";
import { useUiStore } from "@justerp/engine";
import { server } from "../test/msw/server.js";
import { fakeBackend } from "../test/msw/handlers.js";
import {
  customerFormView,
  customerListView,
  customerMeta,
  customerRecords,
} from "../test/fixtures.js";
import { renderWithProviders } from "../test/render.js";
import { FormView } from "./FormView.js";

// Views subscribe to realtime hints; stub the channel surface so view tests
// stay on the unit side (the hook itself is covered in engine/realtime.test).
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

const ENTITY = "test.Customer";

function useBackend() {
  server.use(
    ...fakeBackend(ENTITY, {
      meta: customerMeta,
      formView: customerFormView,
      listView: customerListView,
      records: customerRecords,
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

function renderForm(documentId: string | null = null) {
  return renderWithProviders(
    <>
      <FormView entity={ENTITY} documentId={documentId} />
      <ToastProbe />
    </>,
  );
}

describe("<FormView>", () => {
  it("renders the layout tree and creates a record with no entity code", async () => {
    useBackend();
    const user = userEvent.setup();
    renderForm();

    await user.type(await screen.findByLabelText(/Customer name/), "Initech");
    await user.type(screen.getByLabelText(/Email/), "hello@initech.example");
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText("Saved")).toBeInTheDocument();
    const page = await getApi().listDocuments(ENTITY);
    const created = page.items.find((item) => item["customer_name"] === "Initech");
    expect(created).toBeDefined();
    expect(created?.["email"]).toBe("hello@initech.example");
  });

  it("blocks an empty required field with a validation error", async () => {
    useBackend();
    const user = userEvent.setup();
    renderForm();
    await screen.findByLabelText(/Customer name/);

    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText(/is required/i)).toBeInTheDocument();
  });

  it("maps 400 field errors onto the form fields", async () => {
    useBackend();
    server.use(
      http.post(`/api/v1/resource/${ENTITY}`, () =>
        HttpResponse.json(
          { errors: [{ field: "email", message: "Enter a valid email address." }] },
          { status: 400 },
        ),
      ),
    );
    const user = userEvent.setup();
    renderForm();

    await user.type(await screen.findByLabelText(/Customer name/), "Initech");
    await user.type(screen.getByLabelText(/Email/), "not-an-email");
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText("Enter a valid email address.")).toBeInTheDocument();
  });

  it("maps a duplicate 409 onto the field without the conflict banner", async () => {
    useBackend();
    server.use(
      http.post(`/api/v1/resource/${ENTITY}`, () =>
        HttpResponse.json(
          {
            title: "Duplicate test.Customer: email already exists",
            errors: [{ field: "email", code: "duplicate", message: "already exists" }],
            details: { constraint: "uq_customer_tenant_id_email", field: "email" },
          },
          { status: 409 },
        ),
      ),
    );
    const user = userEvent.setup();
    renderForm();

    await user.type(await screen.findByLabelText(/Customer name/), "Initech");
    await user.type(screen.getByLabelText(/Email/), "acme@example.com");
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText("already exists")).toBeInTheDocument();
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  });

  it("keeps the form usable while the activity requests hang or fail", async () => {
    // The panel must never take down the form: the timeline never
    // resolves and mentionable fails, yet the record still renders and
    // the panel stays in its own loading state (issue 168 follow-up).
    useBackend();
    server.use(
      http.get("/api/v1/resource/test.Customer/rec-1/timeline", () => {
        return new Promise(() => {});
      }),
      http.get("/api/v1/resource/test.Customer/rec-1/mentionable", () => {
        return HttpResponse.json({ title: "boom" }, { status: 500 });
      }),
    );
    renderForm("rec-1");
    expect(await screen.findByLabelText(/Customer name/)).toBeInTheDocument();
    expect(await screen.findByText("Acme")).toBeInTheDocument();
    expect(await screen.findByLabelText("Loading activity")).toBeInTheDocument();
  });

  it("titles a new form and an existing record", async () => {
    useBackend();
    const { unmount } = renderForm();
    expect(await screen.findByRole("heading", { name: "New Customer" })).toBeInTheDocument();
    unmount();

    renderForm("rec-1");
    expect(await screen.findByRole("heading", { name: "Acme" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Customer" })).not.toBeInTheDocument();
  });

  it("shows the conflict banner on 409 and reloads on demand", async () => {
    useBackend();
    server.use(
      http.patch(`/api/v1/resource/${ENTITY}/:id`, () =>
        HttpResponse.json(
          { title: "modified concurrently", details: { current_version: 3 } },
          { status: 409 },
        ),
      ),
    );
    const user = userEvent.setup();
    renderForm("rec-1");
    const nameInput = (await screen.findByLabelText(/Customer name/)) as HTMLInputElement;
    expect(nameInput.value).toBe("Acme");

    await user.clear(nameInput);
    await user.type(nameInput, "Acme renamed");
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(
      await screen.findByRole("alertdialog", { name: /changed by someone else/i }),
    ).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Reload" }));
    await waitFor(() => {
      expect((screen.getByLabelText(/Customer name/) as HTMLInputElement).value).toBe("Acme");
    });
  });

  it("edits a record with PATCH including the version", async () => {
    useBackend();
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
    renderForm("rec-1");

    const nameInput = (await screen.findByLabelText(/Customer name/)) as HTMLInputElement;
    await user.clear(nameInput);
    await user.type(nameInput, "Acme Corp");
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText("Saved")).toBeInTheDocument();
    await waitFor(() => {
      expect(bodies).toHaveLength(1);
    });
    const body = bodies[0] as Record<string, unknown>;
    expect(body["customer_name"]).toBe("Acme Corp");
    expect(body["version"]).toBe(2);
  });

  it("shows an unsaved-changes marker while dirty", async () => {
    useBackend();
    const user = userEvent.setup();
    renderForm();

    expect(screen.queryByLabelText("Unsaved changes")).not.toBeInTheDocument();
    await user.type(await screen.findByLabelText(/Customer name/), "x");
    expect(await screen.findByLabelText("Unsaved changes")).toBeInTheDocument();
  });

  it("hides fields whose depends_on does not match", async () => {
    const meta = {
      ...customerMeta,
      fields: [
        ...customerMeta.fields,
        {
          name: "vip_code",
          type: "data" as const,
          label: "VIP code",
          depends_on: "doc.status == 'Active'",
        },
      ],
    };
    const formView = {
      ...customerFormView,
      layout: [
        {
          section: { id: "sec_main", label: "Main", columns: 1 },
          children: [
            { field: { id: "f_status", field: "status" } },
            { field: { id: "f_vip", field: "vip_code" } },
          ],
        },
      ],
    };
    server.use(...fakeBackend(ENTITY, { meta, formView, records: customerRecords }));
    const user = userEvent.setup();
    renderForm();

    await screen.findByLabelText(/Status/);
    expect(screen.queryByLabelText(/VIP code/)).not.toBeInTheDocument();
    await user.click(screen.getByRole("combobox", { name: "Status" }));
    await user.click(await screen.findByRole("option", { name: "Active" }));
    expect(await screen.findByLabelText(/VIP code/)).toBeInTheDocument();
  });

  it("never submits read-only fields", async () => {
    const meta = {
      ...customerMeta,
      fields: [
        ...customerMeta.fields,
        { name: "owner", type: "data" as const, label: "Owner", read_only: true },
      ],
    };
    const formView = {
      ...customerFormView,
      layout: [
        {
          section: { id: "sec_main", label: "Main", columns: 1 },
          children: [
            { field: { id: "f_name", field: "customer_name" } },
            { field: { id: "f_owner", field: "owner" } },
          ],
        },
      ],
    };
    const bodies: unknown[] = [];
    server.events.on("request:start", ({ request }) => {
      const url = new URL(request.url);
      if (request.method === "POST" && url.pathname.startsWith("/api/v1/resource")) {
        void request
          .clone()
          .json()
          .then((body: unknown) => {
            bodies.push(body);
          })
          .catch(() => undefined);
      }
    });
    server.use(...fakeBackend(ENTITY, { meta, formView, records: customerRecords }));
    const user = userEvent.setup();
    renderForm();

    await user.type(await screen.findByLabelText(/Customer name/), "Initech");
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText("Saved")).toBeInTheDocument();
    await waitFor(() => {
      expect(bodies).toHaveLength(1);
    });
    expect(bodies[0]).not.toHaveProperty("owner");
  });

  it("renders the server forbidden message instead of a blank page", async () => {
    useBackend();
    server.use(
      http.get(`/api/v1/resource/${ENTITY}/:id`, () =>
        HttpResponse.json(
          { type: "forbidden", title: "test.Customer: 'read' not allowed for role viewer" },
          { status: 403 },
        ),
      ),
    );
    renderForm("rec-1");

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Could not load this record.");
    expect(alert).toHaveTextContent("test.Customer: 'read' not allowed for role viewer");
  });

  it("shows header chrome and discards unsaved changes", async () => {
    useBackend();
    const user = userEvent.setup();
    renderForm("rec-1");
    await screen.findByLabelText(/Customer name/);

    expect(screen.getByRole("link", { name: "Back to Customer" })).toHaveAttribute(
      "href",
      "/app/test.Customer",
    );
    // The header chip shows the naming-series `name`, never the UUID.
    expect(screen.getByText("CUST-00001")).toBeInTheDocument();
    expect(screen.queryByText("rec-1")).toBeNull();
    expect(screen.getByTitle("Status: Active")).toHaveTextContent("Active");

    await user.type(screen.getByLabelText(/Customer name/), " Jr");
    expect(await screen.findByLabelText("Unsaved changes")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Discard" }));
    expect(screen.queryByLabelText("Unsaved changes")).not.toBeInTheDocument();
  });

  it("hides the redundant label when it repeats the section title", async () => {
    useBackend();
    renderForm("rec-1");
    await screen.findByLabelText(/Customer name/);

    // The "Notes" card holds a single "Notes" field: the visible card
    // title carries the name, the control label stays associated but hidden.
    // The card itself carries `aria-label="Notes"`, so scope to textboxes.
    const area = screen.getByRole("textbox", { name: "Notes" });
    const notesLabel = document.querySelector(`label[for="${area.id}"]`);
    expect(notesLabel).not.toBeNull();
    expect(notesLabel).toHaveClass("sr-only");
    // Other fields keep their visible labels.
    const nameLabel = document.querySelector(
      `label[for="${screen.getByRole("textbox", { name: /Customer name/ }).id}"]`,
    );
    expect(nameLabel).not.toHaveClass("sr-only");
  });

  it("treats custom-storage fields like any other field", async () => {
    const meta = {
      ...customerMeta,
      fields: [
        ...customerMeta.fields,
        { name: "x_region", type: "data" as const, label: "Region", storage: "custom" as const },
      ],
    };
    const formView = {
      ...customerFormView,
      layout: [
        {
          section: { id: "sec_main", label: "Main", columns: 1 },
          children: [
            { field: { id: "f_name", field: "customer_name" } },
            { field: { id: "f_region", field: "x_region" } },
          ],
        },
      ],
    };
    server.use(...fakeBackend(ENTITY, { meta, formView, records: customerRecords }));
    const user = userEvent.setup();
    renderForm();

    await user.type(await screen.findByLabelText(/Customer name/), "Initech");
    await user.type(await screen.findByLabelText(/Region/), "EMEA");
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText("Saved")).toBeInTheDocument();
    const page = await getApi().listDocuments(ENTITY);
    expect(
      page.items.some((item) => item["customer_name"] === "Initech" && item["x_region"] === "EMEA"),
    ).toBe(true);
  });
});
