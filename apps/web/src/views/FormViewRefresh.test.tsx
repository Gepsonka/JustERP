import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { useState, type JSX, type ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import {
  frontendRegistry,
  I18nProvider,
  resourceKeys,
  useSessionStore,
  type CompiledView,
  type EntityMeta,
} from "@justerp/engine";
import { registerDefaultWidgets } from "@justerp/ui";
import { server } from "../test/msw/server.js";
import { fakeBackend } from "../test/msw/handlers.js";
import {
  customerFormView,
  customerListView,
  customerMeta,
  customerRecords,
} from "../test/fixtures.js";
import { testI18nMessages } from "../test/render.js";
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

function productionWrapper(queryClient: QueryClient) {
  registerDefaultWidgets(frontendRegistry);
  useSessionStore.getState().setSession({
    tenantId: "tenant-1",
    userId: "user-1",
    email: "test@example.com",
    accessToken: "test-token",
  });
  return function Wrapper({ children }: { children: ReactNode }): JSX.Element {
    return (
      <QueryClientProvider client={queryClient}>
        <I18nProvider initialLanguage="en" initialMessages={testI18nMessages()}>
          <MemoryRouter initialEntries={["/"]}>{children}</MemoryRouter>
        </I18nProvider>
      </QueryClientProvider>
    );
  };
}

function Toggle() {
  const [show, setShow] = useState(true);
  return (
    <>
      <button onClick={() => setShow((show) => !show)}>toggle</button>
      {show ? <FormView entity={ENTITY} documentId="rec-1" /> : <p>away</p>}
    </>
  );
}

function statusField(): HTMLElement {
  return screen.getByRole("combobox", { name: /Status/ });
}

const FILE_ENTITY = "test.FileDoc";
const FILE_ID = "0193d5a0-0000-7000-8000-000000000001";

const fileMeta: EntityMeta = {
  key: FILE_ENTITY,
  module: "test",
  table: "test.filedoc",
  label: "File doc",
  title_field: "title",
  search_fields: ["title"],
  metadata_version: 1,
  fields: [
    { name: "title", type: "data", label: "Title", required: true },
    { name: "files", type: "attachment", label: "Files" },
  ],
  views: {},
};

const fileFormView: CompiledView = {
  key: `${FILE_ENTITY}.form`,
  view_type: "form",
  layout: [
    {
      section: { id: "sec_main", label: "Main" },
      children: [
        { field: { id: "f_title", field: "title" } },
        { field: { id: "f_files", field: "files" } },
      ],
    },
  ],
};

function fileAttachment() {
  return {
    id: FILE_ID,
    entity: FILE_ENTITY,
    parent_id: "doc-1",
    field_name: "files",
    filename: "invoice.pdf",
    content_type: "application/pdf",
    size: 2048,
    checksum_sha256: null,
    status: "attached",
    uploaded_by: null,
    attached_at: "2026-10-26T10:00:00+00:00",
    download_url: "https://files.test/invoice.pdf?sig=1",
    expires_in: 900,
  };
}

function FileToggle() {
  const [show, setShow] = useState(true);
  return (
    <>
      <button onClick={() => setShow((show) => !show)}>toggle</button>
      {show ? <FormView entity={FILE_ENTITY} documentId="doc-1" /> : <p>away</p>}
    </>
  );
}

describe("<FormView> attachment rehydration on server refresh (issue 274)", () => {
  it("shows download links again after a clean same-version move", async () => {
    server.use(
      ...fakeBackend(FILE_ENTITY, {
        meta: fileMeta,
        formView: fileFormView,
        records: [{ id: "doc-1", title: "Printer", files: [FILE_ID], version: 1 }],
      }),
      http.get(`/api/v1/resource/${FILE_ENTITY}/doc-1/attachments`, () =>
        HttpResponse.json({ items: [fileAttachment()] }),
      ),
    );
    const user = userEvent.setup();
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: Infinity, staleTime: 30_000 } },
    });
    render(<FileToggle />, { wrapper: productionWrapper(queryClient) });

    await screen.findByRole("link", { name: "Download invoice.pdf" });

    // The server retitles the document without moving the version; the
    // clean form adopts the refetch and must rehydrate the file ids.
    server.use(
      http.get(`/api/v1/resource/${FILE_ENTITY}/doc-1`, () =>
        HttpResponse.json({
          id: "doc-1",
          title: "Printer v2",
          files: [FILE_ID],
          version: 1,
        }),
      ),
    );
    await user.click(screen.getByRole("button", { name: "toggle" }));
    await screen.findByText("away");
    await user.click(screen.getByRole("button", { name: "toggle" }));

    await screen.findByLabelText(/Title/);
    await waitFor(() => expect(screen.getByLabelText(/Title/)).toHaveValue("Printer v2"));
    expect(await screen.findByRole("link", { name: "Download invoice.pdf" })).toBeInTheDocument();
  });
});

function useStaleBackend(): void {
  server.use(
    ...fakeBackend(ENTITY, {
      meta: customerMeta,
      formView: customerFormView,
      listView: customerListView,
      records: customerRecords.map((record) =>
        record["id"] === "rec-1" ? { ...record, status: "Lead", version: 2 } : { ...record },
      ),
    }),
  );
}

/** The server moves the status without moving the version (raw SQL). */
function moveStatusServerSide(): void {
  server.use(
    http.get("/api/v1/resource/test.Customer/rec-1", () =>
      HttpResponse.json({
        id: "rec-1",
        name: "CUST-00001",
        customer_name: "Acme",
        status: "Active",
        version: 2,
      }),
    ),
  );
}

describe("<FormView> refresh on same-version server moves (issue 274)", () => {
  it("adopts the moved status when the form is clean", async () => {
    useStaleBackend();
    const user = userEvent.setup();
    // Production-like cache: a remount inside the 30s stale window reuses
    // the cached copy first, then the revisit refetch lands fresher data.
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: Infinity, staleTime: 30_000 } },
    });
    render(<Toggle />, { wrapper: productionWrapper(queryClient) });

    await screen.findByLabelText(/Customer name/);
    await waitFor(() => expect(statusField()).toHaveTextContent("Lead"));

    moveStatusServerSide();
    await user.click(screen.getByRole("button", { name: "toggle" }));
    await screen.findByText("away");
    await user.click(screen.getByRole("button", { name: "toggle" }));
    await screen.findByLabelText(/Customer name/);

    await waitFor(() => expect(statusField()).toHaveTextContent("Active"));
  });

  it("keeps the user's edits and raises the banner when the form is dirty", async () => {
    useStaleBackend();
    const user = userEvent.setup();
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: Infinity, staleTime: 30_000 } },
    });
    render(<FormView entity={ENTITY} documentId="rec-1" />, {
      wrapper: productionWrapper(queryClient),
    });

    const name = await screen.findByLabelText(/Customer name/);
    await waitFor(() => expect(statusField()).toHaveTextContent("Lead"));
    await user.type(name, " (edited)");
    await waitFor(() => expect(name).toHaveValue("Acme (edited)"));

    // The server moves under the mounted, dirty form (e.g. a realtime-hint
    // refetch): the user's edits win and the banner offers the reload path.
    moveStatusServerSide();
    await queryClient.invalidateQueries();

    await waitFor(() =>
      expect(
        screen.getByRole("alertdialog", { name: /changed by someone else/i }),
      ).toBeInTheDocument(),
    );
    expect(statusField()).toHaveTextContent("Lead");
    expect(name).toHaveValue("Acme (edited)");
  });

  it("leaves a dirty form alone on an unchanged refetch", async () => {
    useStaleBackend();
    const user = userEvent.setup();
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: Infinity, staleTime: 30_000 } },
    });
    render(<FormView entity={ENTITY} documentId="rec-1" />, {
      wrapper: productionWrapper(queryClient),
    });

    const name = await screen.findByLabelText(/Customer name/);
    await waitFor(() => expect(statusField()).toHaveTextContent("Lead"));
    await user.type(name, " (edited)");
    await waitFor(() => expect(name).toHaveValue("Acme (edited)"));

    // A focus refetch that returns identical data must not raise the banner:
    // structural sharing keeps the document reference, so there is nothing
    // to adopt. The counter proves the refetch happened.
    let hits = 0;
    server.use(
      http.get("/api/v1/resource/test.Customer/rec-1", () => {
        hits += 1;
        return HttpResponse.json({
          id: "rec-1",
          name: "CUST-00001",
          customer_name: "Acme",
          email: "acme@example.com",
          status: "Lead",
          version: 2,
        });
      }),
    );
    await queryClient.invalidateQueries();
    await waitFor(() => expect(hits).toBeGreaterThan(0));
    await waitFor(() => expect(queryClient.isFetching()).toBe(0));
    expect(
      screen.queryByRole("alertdialog", { name: /changed by someone else/i }),
    ).not.toBeInTheDocument();
    expect(name).toHaveValue("Acme (edited)");
  });

  it("raises no banner after the user's own save lands again", async () => {
    useStaleBackend();
    const user = userEvent.setup();
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: Infinity, staleTime: 30_000 } },
    });
    render(<FormView entity={ENTITY} documentId="rec-1" />, {
      wrapper: productionWrapper(queryClient),
    });

    const name = await screen.findByLabelText(/Customer name/);
    await waitFor(() => expect(statusField()).toHaveTextContent("Lead"));
    await user.type(name, " (saved)");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(name).toHaveValue("Acme (saved)"));

    // Edit again, then let a refetch bring back exactly what the save
    // wrote (new version, identical content): the content baseline Adopted
    // at save time matches, so no banner may appear.
    await user.type(name, " (more)");
    await waitFor(() => expect(name).toHaveValue("Acme (saved) (more)"));
    await queryClient.invalidateQueries();
    await waitFor(() => expect(queryClient.isFetching()).toBe(0));
    expect(
      screen.queryByRole("alertdialog", { name: /changed by someone else/i }),
    ).not.toBeInTheDocument();
    expect(name).toHaveValue("Acme (saved) (more)");
  });
});

describe("<FormView> version moves on dirty forms (issue 287)", () => {
  function renderDirtyForm(queryClient: QueryClient) {
    render(<FormView entity={ENTITY} documentId="rec-1" />, {
      wrapper: productionWrapper(queryClient),
    });
    return screen.findByLabelText(/Customer name/);
  }

  function freshQueryClient(): QueryClient {
    return new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: Infinity, staleTime: 30_000 } },
    });
  }

  /** Someone else saves while the form is open: version and content move. */
  function moveVersionServerSide(version: number): void {
    server.use(
      http.get("/api/v1/resource/test.Customer/rec-1", () =>
        HttpResponse.json({
          id: "rec-1",
          name: "CUST-00001",
          customer_name: "Acme",
          email: "acme@example.com",
          status: "Active",
          version,
        }),
      ),
    );
  }

  it("shows the banner and keeps the edits when someone else moves the version", async () => {
    useStaleBackend();
    const user = userEvent.setup();
    const queryClient = freshQueryClient();
    const name = await renderDirtyForm(queryClient);

    await waitFor(() => expect(statusField()).toHaveTextContent("Lead"));
    await user.type(name, " (edited)");
    await waitFor(() => expect(name).toHaveValue("Acme (edited)"));

    // A realtime hint for the open document invalidates its detail query;
    // the refetch lands the moved version under the dirty form.
    moveVersionServerSide(3);
    await queryClient.invalidateQueries({
      queryKey: resourceKeys.detail(ENTITY, "rec-1"),
    });

    await waitFor(() =>
      expect(
        screen.getByRole("alertdialog", { name: /changed by someone else/i }),
      ).toBeInTheDocument(),
    );
    // Nothing is reset silently: the user's edits and the server's status
    // both stay where they were.
    expect(name).toHaveValue("Acme (edited)");
    expect(statusField()).toHaveTextContent("Lead");
  });

  it("reloads the moved version on demand and clears the banner", async () => {
    useStaleBackend();
    const user = userEvent.setup();
    const queryClient = freshQueryClient();
    const name = await renderDirtyForm(queryClient);

    await waitFor(() => expect(statusField()).toHaveTextContent("Lead"));
    await user.type(name, " (edited)");
    await waitFor(() => expect(name).toHaveValue("Acme (edited)"));
    moveVersionServerSide(3);
    await queryClient.invalidateQueries();
    await screen.findByRole("alertdialog", { name: /changed by someone else/i });

    await user.click(screen.getByRole("button", { name: "Reload" }));

    await waitFor(() => expect(statusField()).toHaveTextContent("Active"));
    expect(
      screen.queryByRole("alertdialog", { name: /changed by someone else/i }),
    ).not.toBeInTheDocument();
    expect(name).toHaveValue("Acme");
  });

  it("adopts a foreign version move silently when the form is clean", async () => {
    useStaleBackend();
    const queryClient = freshQueryClient();
    await renderDirtyForm(queryClient);

    await waitFor(() => expect(statusField()).toHaveTextContent("Lead"));
    moveVersionServerSide(3);
    await queryClient.invalidateQueries();

    await waitFor(() => expect(statusField()).toHaveTextContent("Active"));
    expect(
      screen.queryByRole("alertdialog", { name: /changed by someone else/i }),
    ).not.toBeInTheDocument();
  });

  it("raises no banner for the echo of the user's own save at a new version", async () => {
    useStaleBackend();
    const user = userEvent.setup();
    const queryClient = freshQueryClient();
    const name = await renderDirtyForm(queryClient);

    await waitFor(() => expect(statusField()).toHaveTextContent("Lead"));
    await user.type(name, " (saved)");
    await user.click(screen.getByRole("button", { name: "Save" }));
    // The save adopts cleanly: the form is clean again.
    await waitFor(() => expect(screen.getByRole("button", { name: "Discard" })).toBeDisabled());

    // A server write that bumps the version without touching editable
    // fields echoes the adopted baseline: no banner may appear.
    server.use(
      http.get("/api/v1/resource/test.Customer/rec-1", () =>
        HttpResponse.json({
          id: "rec-1",
          name: "CUST-00001",
          customer_name: "Acme (saved)",
          email: "acme@example.com",
          status: "Lead",
          version: 4,
        }),
      ),
    );
    await user.type(name, " (more)");
    await waitFor(() => expect(name).toHaveValue("Acme (saved) (more)"));
    await queryClient.invalidateQueries();
    await waitFor(() => expect(queryClient.isFetching()).toBe(0));
    expect(
      screen.queryByRole("alertdialog", { name: /changed by someone else/i }),
    ).not.toBeInTheDocument();
    expect(name).toHaveValue("Acme (saved) (more)");
  });
});
