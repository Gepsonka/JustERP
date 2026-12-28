import {
  setTimeZone,
  today,
  useUiStore,
  type CompiledView,
  type EntityMeta,
} from "@justerp/engine";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it, onTestFinished, vi } from "vitest";
import { getApi } from "../app/api.js";
import { useTenantMemberships } from "../app/useTenantMemberships.js";
import {
  companyMeta,
  companyRecords,
  customerFormView,
  customerListView,
  customerMeta,
  customerRecords,
} from "../test/fixtures.js";
import { fakeBackend } from "../test/msw/handlers.js";
import { noContent } from "../test/msw/noContent.js";
import { server } from "../test/msw/server.js";
import { renderWithProviders } from "../test/render.js";
import { FormView } from "./FormView.js";

const ENTITY = "test.Customer";

function useBackend(meta: EntityMeta = customerMeta) {
  server.use(
    ...fakeBackend(ENTITY, {
      meta,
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
    const created = page.items.find((item) => item.customer_name === "Initech");
    expect(created).toBeDefined();
    expect(created?.email).toBe("hello@initech.example");
  });

  it("submits visible metadata defaults", async () => {
    useBackend();
    let body: Record<string, unknown> | null = null;
    server.use(
      http.post(`/api/v1/resource/${ENTITY}`, async ({ request }) => {
        body = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json(
          { id: "new-1", name: "CUST-1", version: 1, ...body },
          { status: 201 },
        );
      }),
    );
    const user = userEvent.setup();
    renderForm();

    await user.type(await screen.findByLabelText(/Customer name/), "Defaultless");
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(body).not.toBeNull());
    // status has default "Lead": the form shows and submits it.
    expect(body).toMatchObject({ status: "Lead", customer_name: "Defaultless" });
  });

  it("starts a new record at local midnight of the day chosen in the calendar", async () => {
    vi.stubEnv("TZ", "Europe/Budapest");
    const fields = customerMeta.fields.map((field) =>
      field.name === "email" ? { ...field, type: "datetime" } : field,
    );
    useBackend({ ...customerMeta, fields });
    renderWithProviders(<FormView entity={ENTITY} documentId={null} />, {
      route: `/app/${ENTITY}/new?email=2026-07-15`,
    });
    expect(await screen.findByLabelText(/Email/, { selector: "input" })).toHaveValue(
      "2026-07-15T00:00",
    );
    vi.unstubAllEnvs();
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
    expect(await screen.findByLabelText("Loading activity…")).toBeInTheDocument();
  });

  it("titles a new form in the user's language", async () => {
    useBackend();
    renderWithProviders(<FormView entity={ENTITY} documentId={null} />, { language: "hu" });
    expect(await screen.findByRole("heading", { name: "Új Customer" })).toBeInTheDocument();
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
    const nameInput = await screen.findByLabelText<HTMLInputElement>(/Customer name/);
    expect(nameInput.value).toBe("Acme");

    await user.clear(nameInput);
    await user.type(nameInput, "Acme renamed");
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(
      await screen.findByRole("alertdialog", { name: /changed by someone else/i }),
    ).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Reload" }));
    await waitFor(() => {
      expect(screen.getByLabelText<HTMLInputElement>(/Customer name/).value).toBe("Acme");
    });
  });

  it("asks for the person's time zone again after a company was saved", async () => {
    server.use(...fakeBackend("core.Company", { meta: companyMeta, records: companyRecords }));
    let asked = 0;
    server.events.on("request:start", ({ request }) => {
      if (new URL(request.url).pathname === "/api/v1/session/tenants") asked += 1;
    });
    function Shell(): null {
      useTenantMemberships();
      return null;
    }
    const id = String(companyRecords[0]?.id);
    renderWithProviders(
      <>
        <Shell />
        <FormView entity="core.Company" documentId={id} />
      </>,
    );
    const name = await screen.findByLabelText(/Company name/);
    await waitFor(() => expect(asked).toBe(1));
    await userEvent.type(name, " Ltd");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(asked).toBe(2));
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

    const nameInput = await screen.findByLabelText<HTMLInputElement>(/Customer name/);
    await user.clear(nameInput);
    await user.type(nameInput, "Acme Corp");
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText("Saved")).toBeInTheDocument();
    await waitFor(() => {
      expect(bodies).toHaveLength(1);
    });
    const body = bodies[0] as Record<string, unknown>;
    expect(body.customer_name).toBe("Acme Corp");
    expect(body.version).toBe(2);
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
          children: [{ field: { id: "f_status", field: "status" } }],
        },
        {
          section: { id: "sec_vip", label: "For VIPs", columns: 1 },
          children: [{ field: { id: "f_vip", field: "vip_code" } }],
        },
      ],
    };
    server.use(...fakeBackend(ENTITY, { meta, formView, records: customerRecords }));
    const user = userEvent.setup();
    renderForm();

    await screen.findByLabelText(/Status/);
    expect(screen.queryByLabelText(/VIP code/)).not.toBeInTheDocument();
    // Without a field the section goes too.
    expect(screen.queryByText("For VIPs")).not.toBeInTheDocument();
    await user.click(screen.getByRole("combobox", { name: "Status" }));
    await user.click(await screen.findByRole("option", { name: "Active" }));
    expect(await screen.findByLabelText(/VIP code/)).toBeInTheDocument();
  });

  // At any moment one of the two has another day than UTC.
  it.each(["Pacific/Kiritimati", "Pacific/Pago_Pago"])(
    "shows a section by the day in the person's zone (%s)",
    async (zone) => {
      setTimeZone(zone);
      onTestFinished(() => act(() => setTimeZone(null)));
      const due = { name: "due", type: "data" as const, label: "Due" };
      const formView = {
        ...customerFormView,
        layout: [
          {
            section: { id: "sec_due", label: "For today", columns: 1 },
            children: [{ field: { id: "f_due", field: "due" } }],
          },
        ],
      };
      const depends_on = `today() == date('${today()}')`;
      const meta = { ...customerMeta, fields: [...customerMeta.fields, { ...due, depends_on }] };
      server.use(...fakeBackend(ENTITY, { meta, formView, records: customerRecords }));
      renderForm();

      expect(await screen.findByText("For today")).toBeInTheDocument();
      expect(screen.getByLabelText("Due")).toBeInTheDocument();
    },
  );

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

  it("PATCHes an edited date as an ISO string", async () => {
    // The API only accepts ISO dates on create and update (issue #277:
    // the update path coerces them back to dates server-side); the date
    // widget must keep sending `YYYY-MM-DD`, never a Date or locale text.
    const meta = {
      ...customerMeta,
      fields: [...customerMeta.fields, { name: "since", type: "date" as const, label: "Since" }],
    };
    const formView = {
      ...customerFormView,
      layout: [
        {
          section: { id: "sec_main", label: "Main", columns: 1 },
          children: [
            { field: { id: "f_name", field: "customer_name" } },
            { field: { id: "f_since", field: "since" } },
          ],
        },
      ],
    };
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
    // Fixed month (May 2026): the calendar opens on the stored value's
    // month, so the test never depends on the real clock.
    const records = customerRecords.map((record) =>
      record.id === "rec-1" ? { ...record, since: "2026-05-01" } : record,
    );
    server.use(...fakeBackend(ENTITY, { meta, formView, records }));
    const user = userEvent.setup();
    renderForm("rec-1");

    await user.click(await screen.findByLabelText("Since"));
    // 2026-05-15 is a Friday; the day-picker labels days `PPPP`-style.
    await user.click(await screen.findByRole("button", { name: "Friday, May 15th, 2026" }));
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText("Saved")).toBeInTheDocument();
    await waitFor(() => {
      expect(bodies).toHaveLength(1);
    });
    const body = bodies[0] as Record<string, unknown>;
    expect(body.since).toBe("2026-05-15");
    expect(body.version).toBe(2);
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
      page.items.some((item) => item.customer_name === "Initech" && item.x_region === "EMEA"),
    ).toBe(true);
  });
});

/**
 * Attachments (`ARCHITECTURE.md` §20): the read embeds id lists, the
 * widgets render stored references, and the submit maps back to ids.
 * `test.Ticket` stands in for any entity with `attachment`/`image`
 * fields, like the calendar tests use `test.Task`.
 */
describe("<FormView> attachments", () => {
  const TICKET = "test.Ticket";
  const ATT_ID = "0193d5a0-0000-7000-8000-000000000001";
  const PHOTO_ID = "0193d5a0-0000-7000-8000-000000000002";

  const ticketMeta: EntityMeta = {
    key: TICKET,
    module: "test",
    table: "test.ticket",
    label: "Ticket",
    title_field: "title",
    search_fields: ["title"],
    metadata_version: 1,
    has_attachments: true,
    fields: [
      { name: "title", type: "data", label: "Title", required: true },
      { name: "files", type: "attachment", label: "Files" },
      { name: "photo", type: "image", label: "Photo" },
    ],
    views: {},
  };

  const ticketFormView: CompiledView = {
    key: `${TICKET}.form`,
    view_type: "form",
    layout: [
      {
        section: { id: "sec_main", label: "Main" },
        children: [
          { field: { id: "f_title", field: "title" } },
          { field: { id: "f_files", field: "files" } },
          { field: { id: "f_photo", field: "photo" } },
        ],
      },
    ],
  };

  function stored(filename: string, id: string, field: string) {
    return {
      id,
      entity: TICKET,
      parent_id: "t-1",
      field_name: field,
      filename,
      content_type: "application/pdf",
      size: 2048,
      checksum_sha256: null,
      status: "attached",
      uploaded_by: null,
      attached_at: "2026-10-26T10:00:00+00:00",
      download_url: `https://files.test/${filename}?sig=1`,
      expires_in: 900,
    };
  }

  function useTicketBackend(captured: { post: unknown[]; patch: unknown[]; deleted: string[] }) {
    server.use(
      ...fakeBackend(TICKET, {
        meta: ticketMeta,
        formView: ticketFormView,
        listView: ticketFormView,
        records: [{ id: "t-1", title: "Printer", files: [ATT_ID], photo: PHOTO_ID, version: 1 }],
      }),
      http.get(`/api/v1/resource/${TICKET}/t-1/attachments`, () =>
        HttpResponse.json({
          items: [stored("invoice.pdf", ATT_ID, "files"), stored("front.png", PHOTO_ID, "photo")],
        }),
      ),
      http.post(`/api/v1/resource/${TICKET}/attachments/uploads`, async () =>
        HttpResponse.json(
          {
            id: "0193d5a0-0000-7000-8000-000000000009",
            status: "pending",
            upload_url: "https://storage.test/put/new",
            expires_in: 900,
            filename: "new.pdf",
          },
          { status: 201 },
        ),
      ),
      http.post(`/api/v1/resource/${TICKET}/:id/attachments/uploads`, async () =>
        HttpResponse.json(
          {
            id: "0193d5a0-0000-7000-8000-000000000009",
            status: "pending",
            upload_url: "https://storage.test/put/new",
            expires_in: 900,
            filename: "new.pdf",
          },
          { status: 201 },
        ),
      ),
      http.post(`/api/v1/resource/${TICKET}/attachments/:attachmentId/finalize`, () =>
        HttpResponse.json(stored("new.pdf", "0193d5a0-0000-7000-8000-000000000009", "files")),
      ),
      http.get(`/api/v1/resource/${TICKET}/attachments/:attachmentId`, ({ params }) =>
        HttpResponse.json(stored("new.pdf", String(params.attachmentId), "files")),
      ),
      http.delete(`/api/v1/resource/${TICKET}/attachments/:attachmentId`, ({ params }) => {
        captured.deleted.push(String(params.attachmentId));
        return noContent();
      }),
    );
    server.events.on("request:start", ({ request }) => {
      const url = new URL(request.url);
      if (url.pathname === `/api/v1/resource/${TICKET}` && request.method === "POST") {
        void request
          .clone()
          .json()
          .then((body: unknown) => {
            captured.post.push(body);
          })
          .catch(() => undefined);
      }
      if (url.pathname === `/api/v1/resource/${TICKET}/t-1` && request.method === "PATCH") {
        void request
          .clone()
          .json()
          .then((body: unknown) => {
            captured.patch.push(body);
          })
          .catch(() => undefined);
      }
    });
  }

  /** The browser PUT goes to storage, not the API: answer it, pass the rest on. */
  function stubStoragePut() {
    const realFetch = globalThis.fetch;
    vi.stubGlobal("fetch", (input: RequestInfo | URL, init?: RequestInit) => {
      // eslint-disable-next-line @typescript-eslint/no-base-to-string -- the value is a JSON scalar at runtime; String() is the intended conversion
      if (String(input).startsWith("https://storage.test/")) {
        return Promise.resolve(new Response(null, { status: 200 }));
      }
      return realFetch(input, init);
    });
  }

  function renderTicket(documentId: string | null = "t-1") {
    return renderWithProviders(
      <>
        <FormView entity={TICKET} documentId={documentId} />
        <ToastProbe />
      </>,
    );
  }

  it("hydrates stored file ids and submits them back as id lists", async () => {
    const captured = { post: [], patch: [], deleted: [] } as {
      post: unknown[];
      patch: unknown[];
      deleted: string[];
    };
    useTicketBackend(captured);
    const user = userEvent.setup();
    renderTicket();

    // Hydration swaps the raw ids for references with download links —
    // once in the field, once in the plain attachments section.
    const links = await screen.findAllByRole("link", { name: "Download invoice.pdf" });
    expect(links).toHaveLength(2);
    expect(links[0]).toHaveAttribute("download", "invoice.pdf");
    // The opted-in entity shows the plain attachments section too.
    expect(
      screen.getByRole("list", { name: "Attached files for Attachments" }),
    ).toBeInTheDocument();

    await user.type(await screen.findByLabelText(/Title/), "!");
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Saved")).toBeInTheDocument();
    await waitFor(() => {
      expect(captured.patch).toHaveLength(1);
    });
    // References submit as id lists; the single image submits one id.
    const body = captured.patch[0] as Record<string, unknown>;
    expect(body.files).toEqual([ATT_ID]);
    expect(body.photo).toBe(PHOTO_ID);
  });

  it("is clean again after an edit was taken back or discarded", async () => {
    useTicketBackend({ post: [], patch: [], deleted: [] });
    const user = userEvent.setup();
    renderTicket();
    expect(await screen.findAllByRole("link", { name: "Download invoice.pdf" })).toHaveLength(2);
    const title = screen.getByLabelText(/Title/);

    await user.type(title, "!");
    expect(screen.getByLabelText("Unsaved changes")).toBeInTheDocument();
    await user.type(title, "{Backspace}");
    expect(screen.queryByLabelText("Unsaved changes")).not.toBeInTheDocument();

    await user.type(title, "!");
    await user.click(screen.getByRole("button", { name: "Discard" }));
    // The files keep their names after the values were put back.
    await waitFor(() =>
      expect(screen.getAllByRole("link", { name: "Download invoice.pdf" })).toHaveLength(2),
    );
    expect(screen.queryByLabelText("Unsaved changes")).not.toBeInTheDocument();
  });

  it("uploads a picked file through the presigned flow on a new form", async () => {
    const captured = { post: [], patch: [], deleted: [] } as {
      post: unknown[];
      patch: unknown[];
      deleted: string[];
    };
    useTicketBackend(captured);
    stubStoragePut();
    const user = userEvent.setup();
    renderTicket(null);

    await user.type(await screen.findByLabelText(/Title/), "New ticket");
    await user.upload(
      screen.getByLabelText(/Choose files/),
      new File(["x"], "new.pdf", { type: "application/pdf" }),
    );
    // The reference shows in the field (a new form has no plain section yet).
    expect(await screen.findByRole("link", { name: "Download new.pdf" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Saved")).toBeInTheDocument();
    await waitFor(() => {
      expect(captured.post).toHaveLength(1);
    });
    // The pending upload is claimed by the create.
    const body = captured.post[0] as Record<string, unknown>;
    expect(body.files).toEqual(["0193d5a0-0000-7000-8000-000000000009"]);
  });

  it("goes on with a stored file when the last answer of its upload gets lost", async () => {
    useTicketBackend({ post: [], patch: [], deleted: [] });
    stubStoragePut();
    let started = 0;
    const finalized: unknown[] = [];
    server.use(
      http.post(`/api/v1/resource/${TICKET}/:id/attachments/uploads`, () => {
        started += 1;
        return undefined;
      }),
      http.post(`/api/v1/resource/${TICKET}/attachments/:attachmentId/finalize`, ({ params }) => {
        finalized.push(params.attachmentId);
        return finalized.length === 1 ? HttpResponse.error() : undefined;
      }),
    );
    const user = userEvent.setup();
    renderTicket();
    const files = await screen.findByLabelText("Attachments", { selector: "div" });
    const file = new File(["x"], "new.pdf", { type: "application/pdf", lastModified: 1 });
    const picker = within(files).getByLabelText(/Choose files/);
    await user.upload(picker, file);
    expect(await within(files).findByText(/Upload failed/)).toBeInTheDocument();
    await user.upload(picker, file);
    expect(await within(files).findByRole("link", { name: "Download new.pdf" })).toBeVisible();
    expect(started).toBe(1);
    expect(new Set(finalized).size).toBe(1);

    // Picked once more, it is another file.
    await user.upload(picker, file);
    await waitFor(() => expect(started).toBe(2));
  });

  it("stores a file again when the server refused the last step of its upload", async () => {
    useTicketBackend({ post: [], patch: [], deleted: [] });
    stubStoragePut();
    let started = 0;
    const steps = [
      () => HttpResponse.error(),
      () => HttpResponse.json({ title: "Upload expired" }, { status: 400 }),
    ];
    server.use(
      http.post(`/api/v1/resource/${TICKET}/:id/attachments/uploads`, () => {
        started += 1;
        return undefined;
      }),
      http.post(`/api/v1/resource/${TICKET}/attachments/:attachmentId/finalize`, () =>
        steps.shift()?.(),
      ),
    );
    const user = userEvent.setup();
    renderTicket();
    const files = await screen.findByLabelText("Attachments", { selector: "div" });
    const file = new File(["x"], "new.pdf", { type: "application/pdf", lastModified: 1 });
    const picker = within(files).getByLabelText(/Choose files/);
    for (const left of [1, 0]) {
      await user.upload(picker, file);
      await waitFor(() => expect(steps).toHaveLength(left));
      await waitFor(() => expect(within(files).queryByText("Uploading…")).toBeNull());
      expect(await within(files).findByText(/Upload failed/)).toBeInTheDocument();
      expect(started).toBe(1);
    }
    await user.upload(picker, file);
    expect(await within(files).findByRole("link", { name: "Download new.pdf" })).toBeVisible();
    expect(started).toBe(2);
  });

  it("confirms before removing a stored file", async () => {
    const captured = { post: [], patch: [], deleted: [] } as {
      post: unknown[];
      patch: unknown[];
      deleted: string[];
    };
    useTicketBackend(captured);
    const confirm = vi.fn(() => false);
    vi.stubGlobal("confirm", confirm);
    const user = userEvent.setup();
    renderTicket();

    await screen.findAllByRole("link", { name: "Download invoice.pdf" });
    // Scope to the field: the section lists the same file again.
    const fieldList = screen.getByRole("list", { name: "Attached files for Files" });
    await user.click(within(fieldList).getByRole("button", { name: "Remove invoice.pdf" }));
    // Cancelled: the reference stays, nothing is submitted.
    expect(confirm).toHaveBeenCalledTimes(1);
    expect(
      within(fieldList).getByRole("link", { name: "Download invoice.pdf" }),
    ).toBeInTheDocument();

    confirm.mockReturnValue(true);
    await user.click(within(fieldList).getByRole("button", { name: "Remove invoice.pdf" }));
    await waitFor(() => {
      expect(
        within(fieldList).queryByRole("link", { name: "Download invoice.pdf" }),
      ).not.toBeInTheDocument();
    });
  });
});

describe("<FormView> metadata defaults versus server-owned defaults", () => {
  it("shows required/select/check defaults and submits them", async () => {
    const meta: EntityMeta = {
      ...customerMeta,
      fields: [
        ...customerMeta.fields,
        {
          name: "kind",
          type: "select",
          label: "Kind",
          required: true,
          default: "Standard",
          options: { choices: ["Standard", "Special"] },
        },
        { name: "active", type: "check", label: "Active", default: true },
      ],
    };
    const formView: CompiledView = {
      key: `${ENTITY}.form`,
      view_type: "form",
      layout: [
        {
          section: { id: "sec_main", label: "Main" },
          children: [
            { field: { id: "f_name", field: "customer_name" } },
            { field: { id: "f_kind", field: "kind" } },
            { field: { id: "f_active", field: "active" } },
          ],
        },
      ],
    };
    let body = null as Record<string, unknown> | null; // assigned by the handler below
    server.use(...fakeBackend(ENTITY, { meta, formView, listView: formView, records: [] }));
    server.use(
      http.post(`/api/v1/resource/${ENTITY}`, async ({ request }) => {
        body = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json(
          { id: "new-2", name: "CUST-2", version: 1, ...body },
          { status: 201 },
        );
      }),
    );
    const user = userEvent.setup();
    renderForm();

    expect(await screen.findByLabelText(/Customer name/)).toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: "Kind" })).toHaveTextContent("Standard");
    expect(screen.getByLabelText(/Active/)).toBeChecked();
    await user.type(screen.getByLabelText(/Customer name/), "Defaulted Co");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(body).not.toBeNull());
    expect(body?.kind).toBe("Standard");
    expect(body?.active).toBe(true);
  });

  it.each(["invoicing.SalesInvoice", "invoicing.PurchaseInvoice"])(
    "leaves %s server-owned defaults unfilled and omits them from POST",
    async (entityKey) => {
      const meta: EntityMeta = {
        ...customerMeta,
        key: entityKey,
        fields: [
          { name: "customer_name", type: "data", label: "Customer name", required: true },
          {
            name: "currency_code",
            type: "data",
            label: "Currency",
            default: "USD",
            server_default: true,
          },
          {
            name: "tax_country",
            type: "data",
            label: "Tax country",
            default: "HU",
            server_default: true,
          },
        ],
      };
      const formView: CompiledView = {
        key: `${entityKey}.form`,
        view_type: "form",
        layout: [
          {
            section: { id: "sec_main", label: "Main" },
            children: [
              { field: { id: "f_name", field: "customer_name" } },
              { field: { id: "f_currency", field: "currency_code" } },
              { field: { id: "f_tax", field: "tax_country" } },
            ],
          },
        ],
      };
      let body: Record<string, unknown> | null = null;
      server.use(...fakeBackend(ENTITY, { meta, formView, listView: formView, records: [] }));
      server.use(
        http.post(`/api/v1/resource/${ENTITY}`, async ({ request }) => {
          body = (await request.json()) as Record<string, unknown>;
          return HttpResponse.json(
            { id: "new-3", name: "SINV-1", version: 1, ...body },
            { status: 201 },
          );
        }),
      );
      const user = userEvent.setup();
      renderForm();

      expect(await screen.findByLabelText(/Currency/)).toHaveValue("");
      expect(screen.getByLabelText(/Tax country/)).toHaveValue("");
      await user.type(screen.getByLabelText(/Customer name/), "Defaulted Co");
      await user.click(screen.getByRole("button", { name: "Save" }));
      await waitFor(() => expect(body).not.toBeNull());
      expect(body).not.toHaveProperty("currency_code");
      expect(body).not.toHaveProperty("tax_country");
    },
  );
});
