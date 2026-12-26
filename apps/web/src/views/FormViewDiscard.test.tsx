/**
 * Discard goes back to what the server last confirmed (issue 469), and the
 * next save sends exactly that, with the matching version.
 */
import { useSessionStore, type CompiledView, type EntityMeta } from "@justerp/engine";
import type { QueryClient } from "@tanstack/react-query";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent, { type UserEvent } from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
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
      { name: "Draft", docstatus: 0, edit_roles: [] },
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
    useSessionStore.setState({ roles: ["Clerk"] });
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
    ["a new version", 2],
    // A related document can move content without moving the version.
    ["the same version", 1],
  ])("takes a live update at %s that the edits held back", async (_, version) => {
    const backend = useBackend();
    const { user, queryClient } = await open();
    await type(user, "Title", "Mine");
    Object.assign(backend.record, { title: "Theirs", version });
    await queryClient.invalidateQueries();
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

  it("returns a new document to its defaults", async () => {
    const backend = useBackend();
    const { user } = await open(null);
    await type(user, "Note", "typed");
    await user.click(button("Add row"));

    await changeAndDiscard(user, "Title", "Untitled");
    expect(field("Note")).toHaveValue("");
    expect(screen.queryByLabelText("Item row 1")).not.toBeInTheDocument();
    expect(await nextWrite(user, backend)).toEqual({ title: "Untitled" });
  });

  it.each([
    ["changed", (user: UserEvent) => user.type(field("Item row 1"), "!")],
    ["added", (user: UserEvent) => user.click(button("Add row"))],
    ["removed", (user: UserEvent) => user.click(button("Remove row 1"))],
  ])("puts the saved child rows back after a row was %s", async (_, edit) => {
    const backend = useBackend();
    const { user } = await open();
    await type(user, "Item row 1", "Nut");
    await save(user);

    await edit(user);
    await user.click(button("Discard"));
    expect(field("Item row 1")).toHaveValue("Nut");
    expect(screen.queryByLabelText("Item row 2")).not.toBeInTheDocument();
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
