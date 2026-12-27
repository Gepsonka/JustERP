/**
 * Discard goes back to what the server last confirmed (issue 469), and the
 * next save sends exactly that, with the matching version.
 */
import { useSessionStore, type CompiledView, type EntityMeta } from "@justerp/engine";
import type { QueryClient } from "@tanstack/react-query";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent, { type UserEvent } from "@testing-library/user-event";
import { delay, http, HttpResponse } from "msw";
import { describe, expect, it, vi } from "vitest";
import { server } from "../test/msw/server.js";
import { renderWithProviders, testQueryClient } from "../test/render.js";
import { FormView } from "./FormView.js";

const ENTITY = "test.Doc";
const FILE_ID = "0193d5a0-0000-7000-8000-000000000001";

const META: EntityMeta = {
  key: ENTITY,
  module: "test",
  table: "test.doc",
  label: "Doc",
  title_field: "title",
  search_fields: ["title"],
  metadata_version: 1,
  caller_rights: { create: true, write: true, delete: true, submit: true, cancel: true },
  fields: [
    { name: "title", type: "data", label: "Title", default: "Untitled" },
    { name: "qty", type: "int", label: "Qty" },
    { name: "note", type: "data", label: "Note", allow_on_submit: true },
    {
      name: "lines",
      type: "table",
      label: "Lines",
      options: { fields: [{ name: "item", type: "data", label: "Item" }] },
    },
    { name: "files", type: "attachment", label: "Files" },
  ],
  views: {},
};

const VIEW: CompiledView = {
  key: `${ENTITY}.form`,
  view_type: "form",
  layout: [
    {
      section: { id: "sec_main", label: "Main" },
      children: META.fields.map((field) => ({ field: { id: field.name, field: field.name } })),
    },
  ],
};

const WORKFLOW_META: EntityMeta = {
  ...META,
  workflow: {
    workflow: "Approval",
    entity: ENTITY,
    state_field: "workflow_state",
    initial_state: "Draft",
    states: [
      { name: "Draft", docstatus: 0, edit_roles: ["Clerk"] },
      { name: "Review", docstatus: 0, edit_roles: ["Clerk"] },
    ],
    transitions: [{ name: "Send", from: "Draft", to: "Review", roles: ["Clerk"] }],
  },
};

/** What the server holds, and every body the form wrote. */
interface Backend {
  record: Record<string, unknown>;
  writes: Record<string, unknown>[];
}

function useBackend(meta: EntityMeta = META, extra: Record<string, unknown> = {}): Backend {
  const backend: Backend = {
    record: {
      id: "doc-1",
      title: "Order",
      qty: 2,
      note: "first",
      lines: [{ item: "Bolt" }],
      files: [FILE_ID],
      version: 1,
      ...extra,
    },
    writes: [],
  };
  async function write(request: Request): Promise<Response> {
    const body = (await request.json()) as Record<string, unknown>;
    backend.writes.push(body);
    if (body.version !== backend.record.version) {
      return HttpResponse.json({ title: "modified concurrently" }, { status: 409 });
    }
    Object.assign(backend.record, body, { version: (backend.record.version as number) + 1 });
    return HttpResponse.json(backend.record);
  }
  server.use(
    http.get(`/api/v1/meta/${ENTITY}`, () => HttpResponse.json(meta)),
    http.get(`/api/v1/meta/${ENTITY}/views/form`, () => HttpResponse.json(VIEW)),
    http.get(`/api/v1/resource/${ENTITY}/doc-1`, () => HttpResponse.json({ ...backend.record })),
    http.patch(`/api/v1/resource/${ENTITY}/doc-1`, ({ request }) => write(request)),
    http.get(`/api/v1/settings/${ENTITY}`, () => HttpResponse.json({ ...backend.record })),
    http.patch(`/api/v1/settings/${ENTITY}`, ({ request }) => write(request)),
    http.post(`/api/v1/resource/${ENTITY}`, async ({ request }) => {
      backend.writes.push((await request.json()) as Record<string, unknown>);
      return HttpResponse.json({ title: "no" }, { status: 422 });
    }),
    http.post(`/api/v1/resource/${ENTITY}/doc-1/actions/:action`, ({ params }) => {
      Object.assign(
        backend.record,
        params.action === "submit" ? { docstatus: 1 } : { workflow_state: "Review" },
        { version: (backend.record.version as number) + 1 },
      );
      return HttpResponse.json(backend.record);
    }),
    http.get(`/api/v1/resource/${ENTITY}/doc-1/attachments`, () =>
      HttpResponse.json({
        items: [
          {
            id: FILE_ID,
            entity: ENTITY,
            parent_id: "doc-1",
            field_name: "files",
            filename: "invoice.pdf",
            content_type: "application/pdf",
            size: 2048,
            status: "attached",
            download_url: "https://files.test/invoice.pdf",
            expires_in: 900,
          },
        ],
      }),
    ),
    http.get(`/api/v1/resource/${ENTITY}/doc-1/timeline`, () =>
      HttpResponse.json({ items: [], next_cursor: null }),
    ),
    http.get(`/api/v1/resource/${ENTITY}/doc-1/comments`, () =>
      HttpResponse.json({ items: [], next_cursor: null }),
    ),
    http.get(`/api/v1/resource/${ENTITY}/doc-1/mentionable`, () =>
      HttpResponse.json({ items: [] }),
    ),
    http.get("/api/v1/shares", () => HttpResponse.json({ title: "no" }, { status: 403 })),
  );
  return backend;
}

async function open(
  documentId: string | null = "doc-1",
  { settings = false, queryClient = testQueryClient() } = {},
): Promise<{ user: UserEvent; queryClient: QueryClient }> {
  const user = userEvent.setup();
  renderWithProviders(<FormView entity={ENTITY} documentId={documentId} settings={settings} />, {
    queryClient,
  });
  await screen.findByLabelText("Title");
  return { user, queryClient };
}

const field = (label: string): HTMLElement => screen.getByLabelText(label);
const button = (name: string): HTMLElement => screen.getByRole("button", { name });
const unsaved = (): HTMLElement | null => screen.queryByLabelText("Unsaved changes");
const banner = (): HTMLElement | null =>
  screen.queryByRole("alertdialog", { name: /changed by someone else/i });

async function type(user: UserEvent, label: string, value: string): Promise<void> {
  await user.clear(field(label));
  await user.type(field(label), value);
}

/** The last step of a save: the form is clean again. */
async function save(user: UserEvent): Promise<void> {
  await user.click(button("Save"));
  await waitFor(() => expect(unsaved()).not.toBeInTheDocument());
}

/** Edit, discard, and check that the form shows what it showed before. */
async function changeAndDiscard(user: UserEvent, label: string, confirmed: string) {
  await type(user, label, "scratch");
  await user.click(button("Discard"));
  await waitFor(() => expect(field(label)).toHaveValue(confirmed));
  expect(unsaved()).not.toBeInTheDocument();
}

const RECORD = `/api/v1/resource/${ENTITY}/doc-1`;

/** The server stops handing out `path`, and the form hears of it. */
async function refuse(queryClient: QueryClient, path: string, status: number): Promise<void> {
  server.use(http.get(path, () => HttpResponse.json({ title: "gone" }, { status })));
  await refetch(queryClient);
}

/** Let the next save reach the server, and keep its answer back. */
function holdAnswer(backend: Backend): () => void {
  let release = (): void => undefined;
  const held = new Promise<void>((resolve) => {
    release = resolve;
  });
  async function write({ request }: { request: Request }): Promise<Response> {
    const body = (await request.json()) as Record<string, unknown>;
    backend.writes.push(body);
    Object.assign(backend.record, body, { version: 2 });
    const saved = { ...backend.record };
    await held;
    return HttpResponse.json(saved);
  }
  server.use(
    http.patch(`/api/v1/resource/${ENTITY}/doc-1`, write),
    http.patch(`/api/v1/settings/${ENTITY}`, write),
  );
  return () => release();
}

/** Refetch everything on screen, and wait until the form has drawn the outcome. */
async function refetch(queryClient: QueryClient): Promise<void> {
  await act(async () => {
    await queryClient.invalidateQueries();
    // The query cache tells its subscribers in a later task.
    await delay(10);
  });
}

/** Somebody else changes the document, and the form hears of it. */
async function liveUpdate(
  queryClient: QueryClient,
  backend: Backend,
  change: Record<string, unknown>,
): Promise<void> {
  Object.assign(backend.record, change);
  await refetch(queryClient);
}

/** Save once more and return what that sent. */
async function nextWrite(user: UserEvent, backend: Backend) {
  const before = backend.writes.length;
  await user.click(button("Save"));
  await waitFor(() => expect(backend.writes).toHaveLength(before + 1));
  return backend.writes[before];
}

describe("<FormView> Discard", () => {
  it("goes back to the saved values, not to those of the page load", async () => {
    const backend = useBackend();
    const { user } = await open();
    await type(user, "Title", "Saved");
    await save(user);

    await changeAndDiscard(user, "Title", "Saved");
    expect(await nextWrite(user, backend)).toMatchObject({ title: "Saved", version: 2 });
  });

  it("keeps the submitted document after Submit", async () => {
    const backend = useBackend({ ...META, is_submittable: true }, { docstatus: 0 });
    const { user } = await open();
    await type(user, "Note", "before submit");
    await user.click(button("Submit"));
    await user.click(
      within(await screen.findByRole("dialog")).getByRole("button", { name: /Submit/ }),
    );
    await screen.findByTitle("Document state: Submitted");

    await changeAndDiscard(user, "Note", "before submit");
    expect(await nextWrite(user, backend)).toEqual({ note: "before submit", version: 3 });
  });

  it("keeps what a workflow step saved", async () => {
    const backend = useBackend(WORKFLOW_META, { workflow_state: "Draft" });
    const { user } = await open();
    act(() => useSessionStore.setState({ roles: ["Clerk"] }));
    await type(user, "Title", "Sent");
    await user.click(await screen.findByRole("button", { name: "Send" }));
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: "Send" })).not.toBeInTheDocument(),
    );

    await changeAndDiscard(user, "Title", "Sent");
    expect(await nextWrite(user, backend)).toMatchObject({ title: "Sent", version: 3 });
  });

  it("keeps what Reload in the conflict banner brought", async () => {
    const backend = useBackend();
    const { user } = await open();
    await type(user, "Title", "Mine");
    Object.assign(backend.record, { title: "Theirs", version: 2 });
    await user.click(button("Save"));
    await user.click(await screen.findByRole("button", { name: "Reload" }));
    await waitFor(() => expect(field("Title")).toHaveValue("Theirs"));

    await changeAndDiscard(user, "Title", "Theirs");
    expect(await nextWrite(user, backend)).toMatchObject({ title: "Theirs", version: 2 });
  });

  it("keeps a live update that reached the untouched form", async () => {
    const backend = useBackend();
    const { user, queryClient } = await open();
    Object.assign(backend.record, { title: "Theirs", version: 2 });
    await queryClient.invalidateQueries();
    await waitFor(() => expect(field("Title")).toHaveValue("Theirs"));

    await changeAndDiscard(user, "Title", "Theirs");
    expect(await nextWrite(user, backend)).toMatchObject({ title: "Theirs", version: 2 });
  });

  it.each([
    ["a document", "a new version", 2, false],
    // A related document can move content without moving the version.
    ["a document", "the same version", 1, false],
    ["a settings page", "a new version", 2, true],
  ])("takes on %s a held back update at %s", async (_, __, version, settings) => {
    const backend = useBackend(settings ? { ...META, singleton: true } : META);
    const { user, queryClient } = await open(settings ? null : "doc-1", { settings });
    await type(user, "Title", "Mine");
    await liveUpdate(queryClient, backend, { title: "Theirs", version });
    await waitFor(() => expect(banner()).toBeInTheDocument());

    await user.click(button("Discard"));
    await waitFor(() => expect(field("Title")).toHaveValue("Theirs"));
    expect(unsaved()).not.toBeInTheDocument();
    expect(banner()).not.toBeInTheDocument();
    expect(await nextWrite(user, backend)).toMatchObject({ title: "Theirs", version });
  });

  it("takes the held back update also after a save was refused", async () => {
    const backend = useBackend();
    const { user, queryClient } = await open();
    await type(user, "Title", "Mine");
    Object.assign(backend.record, { title: "Theirs", version: 2 });
    await queryClient.invalidateQueries();
    await waitFor(() => expect(banner()).toBeInTheDocument());
    await user.click(button("Save"));
    await waitFor(() => expect(backend.writes).toHaveLength(1));
    await waitFor(() => expect(banner()).toBeInTheDocument());

    await user.click(button("Discard"));
    await waitFor(() => expect(field("Title")).toHaveValue("Theirs"));
    expect(await nextWrite(user, backend)).toMatchObject({ title: "Theirs", version: 2 });
  });

  it.each([
    ["number", "Qty", { qty: 9 }, "25", "21", "9"],
    ["text", "Title", { title: "Theirs" }, "Orders", "OrderX", "Theirs"],
    ["row cell", "Item row 1", { lines: [{ item: "Nut" }] }, "Bolts", "BoltX", "Nut"],
  ])(
    "keeps a held back update out while a %s is retyped through the old value",
    async (_, label, change, typed, result, theirs) => {
      const backend = useBackend();
      const { user, queryClient } = await open();
      await type(user, label, typed);
      await liveUpdate(queryClient, backend, { ...change, version: 2 });
      await waitFor(() => expect(banner()).toBeInTheDocument());

      // Back to the old value for a moment: the form looks clean.
      await user.type(field(label), "{Backspace}");
      expect(unsaved()).not.toBeInTheDocument();
      expect(banner()).toBeInTheDocument();
      await user.type(field(label), result.slice(-1));
      expect(field(label)).toHaveValue(result);

      expect(await nextWrite(user, backend)).toMatchObject({ version: 1 });
      expect(banner()).toBeInTheDocument();
      await user.click(button("Discard"));
      await waitFor(() => expect(field(label)).toHaveValue(theirs));
      expect(banner()).not.toBeInTheDocument();
    },
  );

  // One save first: the form has then been allowed to take a held update once.
  it("keeps a held back update out also after an earlier save", async () => {
    const backend = useBackend();
    const { user, queryClient } = await open();
    await type(user, "Title", "Saved");
    await save(user);
    await type(user, "Qty", "25");
    await liveUpdate(queryClient, backend, { qty: 9, version: 3 });
    await waitFor(() => expect(banner()).toBeInTheDocument());

    await user.type(field("Qty"), "{Backspace}1");
    expect(field("Qty")).toHaveValue("21");
    expect(banner()).toBeInTheDocument();
  });

  it.each([400, 500])("keeps the banner when a save fails with %i", async (status) => {
    const backend = useBackend();
    const { user, queryClient } = await open();
    await type(user, "Title", "Mine");
    await liveUpdate(queryClient, backend, { title: "Theirs", version: 2 });
    await waitFor(() => expect(banner()).toBeInTheDocument());

    server.use(
      http.patch(`/api/v1/resource/${ENTITY}/doc-1`, () =>
        HttpResponse.json({ title: "not now" }, { status }),
      ),
    );
    await user.click(button("Save"));
    await screen.findByText("not now");
    expect(banner()).toBeInTheDocument();
  });

  it("takes a newer update that arrived during the user's own save", async () => {
    const backend = useBackend();
    const answer = holdAnswer(backend);
    const { user, queryClient } = await open();
    await type(user, "Title", "Mine");
    await user.click(button("Save"));
    await waitFor(() => expect(backend.writes).toHaveLength(1));
    await liveUpdate(queryClient, backend, { title: "Theirs", version: 3 });
    await waitFor(() => expect(banner()).toBeInTheDocument());

    answer();
    await waitFor(() => expect(field("Title")).toHaveValue("Theirs"));
    expect(banner()).not.toBeInTheDocument();
  });

  it("cannot discard what a workflow step is saving", async () => {
    const backend = useBackend(WORKFLOW_META, { workflow_state: "Draft" });
    const answer = holdAnswer(backend);
    const { user } = await open();
    act(() => useSessionStore.setState({ roles: ["Clerk"] }));
    await type(user, "Title", "Sent");
    await user.click(await screen.findByRole("button", { name: "Send" }));
    await waitFor(() => expect(backend.writes).toHaveLength(1));
    expect(unsaved()).toBeInTheDocument();
    expect(button("Discard")).toBeDisabled();
    answer();
    await waitFor(() => expect(unsaved()).not.toBeInTheDocument());
  });

  it.each([
    ["a deleted record", RECORD, 404, false],
    ["a record without the right to it", RECORD, 403, false],
    ["refused settings", `/api/v1/settings/${ENTITY}`, 403, true],
    ["refused metadata", `/api/v1/meta/${ENTITY}`, 403, false],
  ])("replaces an untouched form with the error page for %s", async (_, path, status, settings) => {
    useBackend(settings ? { ...META, singleton: true } : META);
    const { queryClient } = await open(settings ? null : "doc-1", { settings });

    await refuse(queryClient, path, status);
    expect(screen.getByText(/Could not load/)).toBeInTheDocument();
    expect(screen.queryByLabelText("Title")).not.toBeInTheDocument();
  });

  it("keeps edits under the server's message until they are discarded", async () => {
    useBackend();
    const { user, queryClient } = await open();
    await type(user, "Title", "Orders");

    await refuse(queryClient, RECORD, 403);
    expect(screen.getByRole("alert")).toHaveTextContent("Could not load this record. gone");
    // Retyping through the old value must not take the form away.
    await user.type(field("Title"), "{Backspace}");
    expect(field("Title")).toHaveValue("Order");
    await user.type(field("Title"), "X");
    expect(field("Title")).toHaveValue("OrderX");

    await user.click(button("Discard"));
    expect(screen.queryByLabelText("Title")).not.toBeInTheDocument();
  });

  it("does not show a refused record again from the cache", async () => {
    useBackend();
    const queryClient = testQueryClient();
    const form = <FormView entity={ENTITY} documentId="doc-1" />;
    const view = renderWithProviders(form, { queryClient });
    await screen.findByLabelText("Title");
    await refuse(queryClient, RECORD, 403);
    view.unmount();

    renderWithProviders(form, { queryClient });
    expect(screen.getByText("Could not load this record.")).toBeInTheDocument();
    expect(screen.queryByDisplayValue("Order")).not.toBeInTheDocument();
  });

  it("says so when Reload in the banner finds nothing", async () => {
    const backend = useBackend();
    const { user } = await open();
    await type(user, "Title", "Mine");
    Object.assign(backend.record, { title: "Theirs", version: 2 });
    await user.click(button("Save"));
    await waitFor(() => expect(banner()).toBeInTheDocument());

    server.use(http.get(RECORD, () => HttpResponse.json({ title: "gone" }, { status: 404 })));
    await user.click(button("Reload"));
    expect(await screen.findByText(/^Could not load this record\. Not found/)).toBeInTheDocument();
    expect(field("Title")).toHaveValue("Mine");
  });

  // Too many requests passes; an ended session is the session handling's to deal with.
  it.each([429, 401])("keeps an untouched form when a refetch gets %i", async (status) => {
    useBackend();
    const { queryClient } = await open();
    await refuse(queryClient, RECORD, status);
    expect(field("Title")).toHaveValue("Order");
    expect(screen.queryByText(/Could not load/)).not.toBeInTheDocument();
  });

  it("waits for Discard through a second update to a form that looks clean", async () => {
    const backend = useBackend();
    const { user, queryClient } = await open();
    await type(user, "Title", "Orders");
    await liveUpdate(queryClient, backend, { title: "Theirs", version: 2 });
    await user.type(field("Title"), "{Backspace}");
    await liveUpdate(queryClient, backend, { title: "Newer", version: 3 });
    expect(field("Title")).toHaveValue("Order");
    expect(banner()).toBeInTheDocument();

    await user.type(field("Title"), "!");
    await user.click(button("Discard"));
    await waitFor(() => expect(field("Title")).toHaveValue("Newer"));
    expect(await nextWrite(user, backend)).toMatchObject({ version: 3 });
  });

  it.each([
    ["a document", false],
    ["a settings page", true],
  ])("shows no banner on %s for the user's own save heard of early", async (_, settings) => {
    const backend = useBackend(settings ? { ...META, singleton: true } : META);
    const answer = holdAnswer(backend);
    const { user, queryClient } = await open(settings ? null : "doc-1", { settings });
    await type(user, "Title", "Saved");
    await user.click(button("Save"));
    await waitFor(() => expect(backend.writes).toHaveLength(1));
    // What the running save writes cannot be discarded.
    expect(button("Discard")).toBeDisabled();
    await refetch(queryClient);
    await waitFor(() => expect(banner()).toBeInTheDocument());

    answer();
    await waitFor(() => expect(unsaved()).not.toBeInTheDocument());
    await waitFor(() => expect(banner()).not.toBeInTheDocument());
    expect(field("Title")).toHaveValue("Saved");
  });

  it("drops the banner when an update arrives after the Discard", async () => {
    const backend = useBackend();
    const { user, queryClient } = await open();
    await type(user, "Title", "Mine");
    Object.assign(backend.record, { title: "Theirs", version: 2 });
    await user.click(button("Save"));
    await waitFor(() => expect(banner()).toBeInTheDocument());
    await user.click(button("Discard"));

    await refetch(queryClient);
    await waitFor(() => expect(field("Title")).toHaveValue("Theirs"));
    expect(banner()).not.toBeInTheDocument();
  });

  it("drops the banner when the other change is taken back", async () => {
    const backend = useBackend();
    const { user, queryClient } = await open();
    await type(user, "Title", "Mine");
    await liveUpdate(queryClient, backend, { title: "Theirs", version: 2 });
    await waitFor(() => expect(banner()).toBeInTheDocument());

    await liveUpdate(queryClient, backend, { title: "Order", version: 3 });
    await waitFor(() => expect(banner()).not.toBeInTheDocument());
    expect(field("Title")).toHaveValue("Mine");
    expect(await nextWrite(user, backend)).toMatchObject({ title: "Mine", version: 3 });
  });

  it("keeps the edits and the banner when Reload fails", async () => {
    const backend = useBackend();
    const { user } = await open();
    await type(user, "Title", "Mine");
    Object.assign(backend.record, { title: "Theirs", version: 2 });
    await user.click(button("Save"));
    await waitFor(() => expect(banner()).toBeInTheDocument());

    let failed = 0;
    server.use(
      http.get(`/api/v1/resource/${ENTITY}/doc-1`, () => {
        failed += 1;
        return HttpResponse.error();
      }),
    );
    await user.click(button("Reload"));
    await waitFor(() => expect(failed).toBeGreaterThan(0));
    await act(() => delay(50));
    expect(banner()).toBeInTheDocument();
    expect(field("Title")).toHaveValue("Mine");
    expect(unsaved()).toBeInTheDocument();
  });

  it.each([
    ["the record", `/api/v1/resource/${ENTITY}/doc-1`, false],
    ["the settings", `/api/v1/settings/${ENTITY}`, true],
    ["the metadata", `/api/v1/meta/${ENTITY}`, false],
  ])("keeps the edits when refetching %s fails", async (_, path, settings) => {
    const backend = useBackend(settings ? { ...META, singleton: true } : META);
    const { user, queryClient } = await open(settings ? null : "doc-1", { settings });
    await type(user, "Title", "Mine");

    let failed = 0;
    server.use(
      http.get(path, () => {
        failed += 1;
        return HttpResponse.json({ title: "down" }, { status: 503 });
      }),
    );
    await refetch(queryClient);
    expect(failed).toBeGreaterThan(0);
    expect(screen.queryByText(/Could not load/)).not.toBeInTheDocument();
    expect(field("Title")).toHaveValue("Mine");

    // The server is back, with somebody else's change.
    server.resetHandlers();
    useBackend(settings ? { ...META, singleton: true } : META, { title: "Theirs", version: 2 });
    await refetch(queryClient);
    await waitFor(() => expect(banner()).toBeInTheDocument());
    expect(field("Title")).toHaveValue("Mine");
    expect(backend.writes).toHaveLength(0);
  });

  it("tries the file names again on Discard", async () => {
    useBackend();
    server.use(
      http.get(
        `/api/v1/resource/${ENTITY}/doc-1/attachments`,
        () => HttpResponse.json({ title: "down" }, { status: 503 }),
        { once: true },
      ),
    );
    const { user } = await open();
    await type(user, "Title", "Mine");
    expect(screen.queryByRole("link", { name: "Download invoice.pdf" })).not.toBeInTheDocument();

    await user.click(button("Discard"));
    expect(await screen.findByRole("link", { name: "Download invoice.pdf" })).toBeInTheDocument();
  });

  it("returns a new document to its defaults", async () => {
    const backend = useBackend();
    const { user } = await open(null);
    await type(user, "Note", "typed");
    await user.click(button("Add row"));
    await user.type(field("Item row 1"), "Nut");

    await changeAndDiscard(user, "Title", "Untitled");
    expect(field("Note")).toHaveValue("");
    // Not the row as such: an untouched empty one may be on offer.
    expect(screen.queryByDisplayValue("Nut")).not.toBeInTheDocument();
    expect(await nextWrite(user, backend)).toEqual({ title: "Untitled" });
  });

  it.each([
    ["changed", (user: UserEvent) => user.type(field("Item row 1"), "!")],
    [
      "added",
      async (user: UserEvent) => {
        await user.click(button("Add row"));
        await user.type(field("Item row 2"), "Screw");
      },
    ],
    [
      "removed",
      async (user: UserEvent) => {
        await user.click(button("Actions for row 1"));
        await user.click(await screen.findByRole("menuitem", { name: /^Remove/ }));
      },
    ],
  ])("puts the saved child rows back after a row was %s", async (_, edit) => {
    const backend = useBackend();
    const { user } = await open();
    await type(user, "Item row 1", "Nut");
    await save(user);

    await edit(user);
    await user.click(button("Discard"));
    expect(field("Item row 1")).toHaveValue("Nut");
    expect(screen.queryByDisplayValue("Screw")).not.toBeInTheDocument();
    expect(unsaved()).not.toBeInTheDocument();
    expect(await nextWrite(user, backend)).toMatchObject({ lines: [{ item: "Nut" }], version: 2 });
  });

  it("puts a removed attachment back with its name", async () => {
    vi.stubGlobal("confirm", () => true);
    const backend = useBackend();
    const { user } = await open();
    await screen.findByRole("link", { name: "Download invoice.pdf" });
    await type(user, "Title", "Saved");
    await save(user);
    await screen.findByRole("link", { name: "Download invoice.pdf" });

    await user.click(button("Remove invoice.pdf"));
    await user.click(button("Discard"));
    expect(await screen.findByRole("link", { name: "Download invoice.pdf" })).toBeInTheDocument();
    expect(field("Title")).toHaveValue("Saved");
    expect(unsaved()).not.toBeInTheDocument();
    expect(await nextWrite(user, backend)).toMatchObject({ files: [FILE_ID], version: 2 });
  });

  it("goes back to the saved values on a settings page", async () => {
    const backend = useBackend({ ...META, singleton: true });
    const { user } = await open(null, { settings: true });
    await type(user, "Title", "Saved");
    await save(user);

    await changeAndDiscard(user, "Title", "Saved");
    expect(await nextWrite(user, backend)).toMatchObject({ title: "Saved", version: 2 });
  });
});
