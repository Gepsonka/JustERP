import {
  type DocumentRights,
  type EntityMeta,
  frontendRegistry,
  type RecordActionSlotProps,
  resourceKeys,
} from "@justerp/engine";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { delay, http, HttpResponse } from "msw";
import { describe, expect, it, vi } from "vitest";
import { server } from "../test/msw/server.js";
import { renderWithProviders, testQueryClient } from "../test/render.js";
import { type NoWrite, recordRights } from "../test/rights.js";
import { FormView } from "./FormView.js";

const ENTITY = "test.Note";
const FIELDS: EntityMeta["fields"] = [
  { name: "title", type: "data", label: "Title", required: true },
  { name: "memo", type: "data", label: "Memo" },
];
/** The server's answer for a record without the right to change it. */
const readOnly = (cause: NoWrite): DocumentRights => recordRights({ fields: FIELDS }, cause);
const RECORD = { id: "n-1", name: "NOTE-1", title: "Milk", version: 1 };

type Rights = Record<"create" | "write", boolean>;

interface Backend {
  saved: unknown[];
  /** What the server says about the record now. */
  rights: DocumentRights;
  row: Record<string, unknown>;
}

/** `roles` is what the roles allow, `record` what the server says about the record. */
function useBackend(
  roles: Rights,
  record: Partial<DocumentRights> = {},
  more: Partial<EntityMeta> = {},
): Backend {
  const backend: Backend = {
    saved: [],
    rights: { ...recordRights({ fields: FIELDS }), ...record },
    row: { ...RECORD },
  };
  const meta: EntityMeta = {
    key: ENTITY,
    module: "test",
    table: "test.note",
    label: "Note",
    metadata_version: 1,
    caller_rights: roles,
    fields: FIELDS,
    views: {},
    ...more,
  };
  server.use(
    http.get(`/api/v1/meta/${ENTITY}`, () => HttpResponse.json(meta)),
    http.get(`/api/v1/meta/${ENTITY}/views/form`, () => HttpResponse.json({}, { status: 404 })),
    http.get(`/api/v1/settings/${ENTITY}`, () => HttpResponse.json(RECORD)),
    http.get(`/api/v1/resource/${ENTITY}/:id`, () => HttpResponse.json(backend.row)),
    http.get(`/api/v1/resource/${ENTITY}/:id/rights`, () => HttpResponse.json(backend.rights)),
    http.get(`/api/v1/resource/${ENTITY}/:id/:part`, () =>
      HttpResponse.json({ items: [], next_cursor: null }),
    ),
    http.patch(`/api/v1/resource/${ENTITY}/:id`, async ({ request }) => {
      if (!backend.rights.write) {
        const refusal = { title: "Forbidden", detail: "You do not have write access." };
        return HttpResponse.json(refusal, { status: 403 });
      }
      const body = (await request.json()) as object;
      backend.saved.push(body);
      Object.assign(backend.row, body, { version: 2 });
      return HttpResponse.json(backend.row);
    }),
  );
  return backend;
}

function renderForm(
  documentId: string | null,
  settings = false,
  queryClient = testQueryClient(),
): void {
  renderWithProviders(<FormView entity={ENTITY} documentId={documentId} settings={settings} />, {
    queryClient,
  });
}

/** The rights of the record do not come, or come as `answer` says. */
function answerRights(answer: () => Response | Promise<Response>): void {
  server.use(http.get(`/api/v1/resource/${ENTITY}/:id/rights`, answer));
}

const memo = (): Promise<HTMLElement> => screen.findByRole("textbox", { name: "Memo" });
const UNKNOWN = "It is not known yet whether you can change this.";
const READ_ONLY = "You can read this, but not change it.";

const title = (): Promise<HTMLElement> => screen.findByRole("textbox", { name: /Title/ });

async function expectLocked(reason: string): Promise<void> {
  expect(await screen.findByTestId("form-lock-reason")).toHaveTextContent(reason);
  expect(await title()).toHaveAttribute("readonly");
  expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
}

describe("a form without the right to save it", () => {
  const nothing: Rights = { create: false, write: false };
  const all: Rights = { create: true, write: true };

  it("can be read, and says why nothing can be typed", async () => {
    useBackend(nothing, readOnly("role"));
    renderForm("n-1");
    await expectLocked("You can read this, but not change it.");
    expect(await title()).toHaveValue("Milk");
  });

  it("opens for a record that was shared for editing", async () => {
    const { saved } = useBackend(nothing, { write: true });
    const user = userEvent.setup();
    renderForm("n-1");
    await waitFor(async () => expect(await title()).not.toHaveAttribute("readonly"));
    expect(screen.queryByTestId("form-lock-reason")).not.toBeInTheDocument();
    await user.type(await title(), "!");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(saved).toEqual([{ title: "Milk!", version: 1 }]));
  });

  it("closes for a record that a rule keeps from the user", async () => {
    useBackend(all, readOnly("rule"));
    renderForm("n-1");
    await expectLocked("You can read this, but not change it.");
  });

  it("concerns new records too", async () => {
    useBackend({ create: false, write: true });
    renderForm(null);
    await expectLocked("You cannot create records of this kind.");
  });

  it("concerns settings, which nobody creates", async () => {
    const asked: string[] = [];
    useBackend({ create: true, write: false });
    server.use(
      http.get(`/api/v1/resource/${ENTITY}/:id/rights`, ({ request }) => {
        asked.push(request.url);
        return HttpResponse.json(recordRights({ fields: FIELDS }));
      }),
    );
    renderForm(null, true);
    await expectLocked("You can read this, but not change it.");
    expect(asked).toEqual([]);
  });

  it("says that the document is cancelled first: nobody could change that", async () => {
    const backend = useBackend(nothing, readOnly("role"), { is_submittable: true });
    backend.row.docstatus = 2;
    renderForm("n-1");
    await expectLocked("Cancelled — this document is read-only.");
    // Only who may amend it is told to.
    expect(screen.queryByText(/Amend/)).not.toBeInTheDocument();
  });

  it("tells who may do it that a cancelled document can be amended", async () => {
    const backend = useBackend({ create: true, write: true }, {}, { is_submittable: true });
    backend.row.docstatus = 2;
    renderForm("n-1");
    await expectLocked("Amend to correct it.");
    expect(screen.getByRole("button", { name: "Amend" })).toBeEnabled();
  });

  it("keeps the buttons of modules to the same answer", async () => {
    const Button = ({ canWrite }: RecordActionSlotProps) => <p>module: {String(canWrite)}</p>;
    const mod = { name: "stamps", slots: { [`${ENTITY}.form.actions`]: Button } };
    frontendRegistry.registerModule(mod);
    try {
      // The roles would allow it, the record does not, and the other way round.
      useBackend(all, readOnly("rule"));
      renderForm("n-1");
      expect(await screen.findByText("module: false")).toBeInTheDocument();
      useBackend(nothing, { write: true });
      renderForm("n-1");
      expect(await screen.findByText("module: true")).toBeInTheDocument();
    } finally {
      frontendRegistry.unregisterModule(mod.name);
    }
  });
});

describe("a form while nobody knows whether it can be saved", () => {
  // The roles say yes, and it is not for them to say.
  const roles: Rights = { create: true, write: true };

  it("stays closed until the answer is there, and says so when that takes long", async () => {
    let arrive = (): void => undefined;
    useBackend(roles);
    answerRights(async () => {
      await new Promise<void>((resolve) => (arrive = resolve));
      return HttpResponse.json(recordRights({ fields: FIELDS }));
    });
    renderForm("n-1");
    expect(await title()).toHaveAttribute("readonly");
    expect(screen.queryByTestId("form-lock-reason")).not.toBeInTheDocument();
    expect(await screen.findByText(UNKNOWN, {}, { timeout: 3000 })).toBeInTheDocument();
    expect(screen.queryByText(READ_ONLY)).not.toBeInTheDocument();
    arrive();
    await waitFor(async () => expect(await title()).not.toHaveAttribute("readonly"));
    expect(screen.queryByText(UNKNOWN)).not.toBeInTheDocument();
  });

  it.each([
    ["an error", () => HttpResponse.json({ title: "x" }, { status: 500 })],
    ["an answer that does not say it", () => HttpResponse.json({ items: [] })],
  ])("does not take %s for a no", async (_, answer) => {
    useBackend(roles);
    answerRights(answer);
    renderForm("n-1");
    expect(await screen.findByText(UNKNOWN, {}, { timeout: 3000 })).toBeInTheDocument();
    expect(await title()).toHaveAttribute("readonly");
  });

  it("asks again when somebody wants that", async () => {
    const user = userEvent.setup();
    useBackend(roles);
    answerRights(() => HttpResponse.json({ title: "x" }, { status: 500 }));
    renderForm("n-1");
    const again = await screen.findByRole("button", { name: "Try again" });
    answerRights(() => HttpResponse.json(recordRights({ fields: FIELDS })));
    await user.click(again);
    await waitFor(async () => expect(await title()).not.toHaveAttribute("readonly"));
  });

  it("asks again by itself after a while", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      useBackend(roles);
      answerRights(() => HttpResponse.json({ title: "x" }, { status: 500 }));
      renderForm("n-1");
      await screen.findByRole("button", { name: "Try again" });
      answerRights(() => HttpResponse.json(recordRights({ fields: FIELDS })));
      await vi.advanceTimersByTimeAsync(11_000);
      await waitFor(async () => expect(await title()).not.toHaveAttribute("readonly"));
    } finally {
      vi.useRealTimers();
    }
  });

  it("goes on with the last answer when a later question fails", async () => {
    const queryClient = testQueryClient();
    useBackend(roles);
    renderForm("n-1", false, queryClient);
    await waitFor(async () => expect(await title()).not.toHaveAttribute("readonly"));
    answerRights(() => HttpResponse.json({ title: "x" }, { status: 500 }));
    const queryKey = resourceKeys.rights(ENTITY, "n-1");
    await act(() => queryClient.invalidateQueries({ queryKey }));
    expect(queryClient.getQueryState(queryKey)?.status).toBe("error");
    expect(await title()).not.toHaveAttribute("readonly");
  });
});

describe("rights that change while the form is open", () => {
  const roles: Rights = { create: true, write: true };

  it("close and open it with whatever refreshes the record", async () => {
    const queryClient = testQueryClient();
    const backend = useBackend(roles);
    renderForm("n-1", false, queryClient);
    await waitFor(async () => expect(await title()).not.toHaveAttribute("readonly"));
    // What a live update invalidates.
    const refresh = () =>
      act(() => queryClient.invalidateQueries({ queryKey: resourceKeys.detail(ENTITY, "n-1") }));
    backend.rights = readOnly("share");
    await refresh();
    await expectLocked(READ_ONLY);
    backend.rights = recordRights({ fields: FIELDS });
    await refresh();
    await waitFor(async () => expect(await title()).not.toHaveAttribute("readonly"));
  });

  it("close it after a refused save, which keeps what was typed", async () => {
    const user = userEvent.setup();
    const backend = useBackend(roles);
    renderForm("n-1");
    await waitFor(async () => expect(await title()).not.toHaveAttribute("readonly"));
    await user.type(await title(), "!");
    backend.rights = readOnly("share");
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText(/^Not saved: You do not have write access\./)).toBeVisible();
    await expectLocked(READ_ONLY);
    expect(await title()).toHaveValue("Milk!");
    expect(await title()).toBeEnabled();
  });

  it.each([
    ["Submit", 0],
    ["Cancel", 1],
  ])("close it after a refused %s", async (action, docstatus) => {
    const user = userEvent.setup();
    const submittable = { is_submittable: true };
    const backend = useBackend(roles, {}, submittable);
    backend.row.docstatus = docstatus;
    server.use(
      http.post(`/api/v1/resource/${ENTITY}/:id/actions/:action`, () =>
        HttpResponse.json({ title: "Forbidden", detail: "No longer yours." }, { status: 403 }),
      ),
    );
    renderForm("n-1");
    await user.click(await screen.findByRole("button", { name: action }));
    const confirm = action === "Submit" ? "Submit" : "Cancel document";
    const dialog = await screen.findByRole("dialog");
    backend.rights = readOnly("share");
    server.use(http.patch(`/api/v1/resource/${ENTITY}/:id`, () => HttpResponse.json(backend.row)));
    await user.click(within(dialog).getByRole("button", { name: confirm }));
    expect(await screen.findByText("No longer yours.")).toBeInTheDocument();
    await expectLocked(READ_ONLY);
  });

  it("close it after one's own save that gave the record away, and keep the focus", async () => {
    const user = userEvent.setup();
    const backend = useBackend(roles);
    server.use(
      http.patch(`/api/v1/resource/${ENTITY}/:id`, async () => {
        await delay(20);
        backend.rights = readOnly("share");
        Object.assign(backend.row, { title: "Milk!", version: 2 });
        return HttpResponse.json(backend.row);
      }),
    );
    renderForm("n-1");
    await waitFor(async () => expect(await title()).not.toHaveAttribute("readonly"));
    await user.type(await title(), "!");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await expectLocked(READ_ONLY);
    await waitFor(() => expect(document.getElementById("form-document-status")).toHaveFocus());
  });

  it("tell somebody whose record was changed meanwhile to copy, not to do it again", async () => {
    const user = userEvent.setup();
    const queryClient = testQueryClient();
    const backend = useBackend(roles);
    renderForm("n-1", false, queryClient);
    await waitFor(async () => expect(await title()).not.toHaveAttribute("readonly"));
    await user.type(await title(), "!");
    Object.assign(backend.row, { title: "Bread", version: 2 });
    const refresh = () => act(() => queryClient.invalidateQueries({ queryKey: resourceKeys.all }));
    await refresh();
    expect(await screen.findByText(/re-apply yours/)).toBeInTheDocument();
    backend.rights = readOnly("share");
    await refresh();
    expect(await screen.findByText(/Copy what you typed/)).toBeInTheDocument();
    expect(screen.queryByText(/re-apply yours/)).not.toBeInTheDocument();
  });
});

describe("a field above one's level", () => {
  const roles: Rights = { create: true, write: true };

  it("is read-only in a form that is open otherwise, and is not sent", async () => {
    const user = userEvent.setup();
    const backend = useBackend(roles, { read_only_fields: ["memo"] });
    renderForm("n-1");
    await waitFor(async () => expect(await title()).not.toHaveAttribute("readonly"));
    expect(await memo()).toHaveAttribute("readonly");
    expect(screen.queryByTestId("form-lock-reason")).not.toBeInTheDocument();
    await user.type(await title(), "!");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(backend.saved).toEqual([{ title: "Milk!", version: 1 }]));
  });

  it("is so in a new record by the roles, and about a stored one the record says it", async () => {
    useBackend(roles, {}, { caller_read_only_fields: ["memo"] });
    renderForm(null);
    expect(await memo()).toHaveAttribute("readonly");
    expect(await title()).not.toHaveAttribute("readonly");
  });

  it("opens with a share, whatever the roles say", async () => {
    useBackend(roles, { read_only_fields: [] }, { caller_read_only_fields: ["title", "memo"] });
    renderForm("n-1");
    await waitFor(async () => expect(await memo()).not.toHaveAttribute("readonly"));
  });

  it("closes a new record of which nothing may be filled in", async () => {
    useBackend(roles, {}, { caller_read_only_fields: ["title", "memo"] });
    renderForm(null);
    await expectLocked("You cannot create records of this kind.");
  });
});
