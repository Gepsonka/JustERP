/** What a form does when an answer gets lost or two writes collide (#421). */
import {
  type EntityMeta,
  type CompiledView,
  metaKeys,
  resourceKeys,
  useUiStore,
} from "@justerp/engine";
import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { useLocation } from "react-router-dom";
import { beforeEach, describe, expect, it } from "vitest";
import { server } from "../test/msw/server.js";
import { renderWithProviders, testQueryClient } from "../test/render.js";
import { FormView } from "./FormView.js";

const ENTITY = "test.Order";
const BASE = `/api/v1/resource/${ENTITY}`;

const meta: EntityMeta = {
  key: ENTITY,
  module: "test",
  table: "test.order",
  label: "Order",
  title_field: "customer_name",
  search_fields: ["customer_name"],
  metadata_version: 1,
  is_submittable: true,
  caller_rights: { create: true, write: true, delete: true, submit: true, cancel: true },
  fields: [
    { name: "customer_name", type: "data", label: "Customer name", required: true },
    { name: "phone", type: "data", label: "Phone" },
  ],
  views: {},
};
const formView: CompiledView = {
  key: `${ENTITY}.form`,
  view_type: "form",
  layout: [
    {
      section: { id: "sec", label: "Main", columns: 1 },
      children: [
        { field: { id: "f_name", field: "customer_name" } },
        { field: { id: "f_phone", field: "phone" } },
      ],
    },
  ],
};

type Row = Record<string, unknown> & { id: string; version: number };
/**
 * `unsent`: the request never arrives. `lost`: it is carried out, but nobody
 * hears of it. `cut`: the answer breaks off after its headers.
 * `emptied`: it breaks off in them, or something in between empties it.
 */
type Fate = "unsent" | "lost" | "cut" | "emptied" | "collision" | "trouble" | "busy";

/** The API's rules for versions and idempotency keys, over a connection that fails on demand. */
class Backend {
  rows: Row[] = [];
  comments: unknown[] = [];
  fates: (Fate | undefined)[] = [];
  writes = 0;
  /** What the user may do with the stored records; taken away by a share or a rule. */
  mayWrite = true;
  readOnlyFields: string[] = [];
  mayCreate = true;
  private answers = new Map<string, { body: string; answer: Row }>();

  private async write(request: Request, carryOut: (body: Row) => Row | Response) {
    this.writes += 1;
    const fate = this.fates.shift();
    const text = await request.text();
    if (fate === "unsent") return HttpResponse.error();
    if (fate === "trouble") return refuse(500, { title: "Something went wrong" });
    if (fate === "busy") return refuse(503, { title: "Try later" });
    if (fate === "collision") return refuse(409, { title: "x", details: { retryable: true } });
    const key = request.headers.get("Idempotency-Key");
    const stored = key === null ? undefined : this.answers.get(key);
    if (stored !== undefined && stored.body !== text) {
      return refuse(422, { title: "x", errors: [{ field: "Idempotency-Key", message: "used" }] });
    }
    const answer = stored?.answer ?? carryOut(JSON.parse(text) as Row);
    if (answer instanceof Response) return answer;
    if (key !== null) this.answers.set(key, { body: text, answer: { ...answer } });
    if (fate === "cut") return cutShort(answer);
    if (fate === "emptied") return new HttpResponse("", { status: 201 });
    return fate === "lost" ? HttpResponse.error() : HttpResponse.json(answer);
  }

  private change(id: unknown, version: number, changes: Record<string, unknown>) {
    if (!this.mayWrite) {
      return refuse(403, { title: "Forbidden", detail: "You do not have write access." });
    }
    const row = this.rows.find((item) => item.id === id);
    if (row?.version !== version) return refuse(409, { title: "modified concurrently" });
    // As with totals over rows: one change can move the version further than by one.
    return Object.assign(row, changes, { version: version + 2, modified_by: "user-1" });
  }

  handlers() {
    return [
      http.get(`/api/v1/meta/${ENTITY}`, () =>
        HttpResponse.json({
          ...meta,
          caller_rights: { ...meta.caller_rights, create: this.mayCreate },
        }),
      ),
      http.get(`/api/v1/meta/${ENTITY}/views/form`, () => HttpResponse.json(formView)),
      http.get(`${BASE}/:id`, ({ params }) =>
        HttpResponse.json(this.rows.find((row) => row.id === params.id)),
      ),
      http.get(`${BASE}/:id/rights`, () =>
        HttpResponse.json({ write: this.mayWrite, read_only_fields: this.readOnlyFields }),
      ),
      http.post(BASE, ({ request }) =>
        this.write(request, (body) => {
          if (!this.mayCreate) return refuse(403, { title: "Forbidden" });
          const id = `rec-${this.rows.length + 1}`;
          const row = { ...body, id, name: id, docstatus: 0, version: 1, modified_by: "user-1" };
          this.rows.push(row);
          return row;
        }),
      ),
      http.patch(`${BASE}/:id`, ({ request, params }) =>
        this.write(request, ({ version, ...changes }) => this.change(params.id, version, changes)),
      ),
      http.post(`${BASE}/:id/actions/:action`, ({ request, params }) =>
        this.write(request, ({ version }) =>
          this.change(params.id, version, { docstatus: params.action === "submit" ? 1 : 2 }),
        ),
      ),
      http.post(`${BASE}/:id/comments`, ({ request }) =>
        this.write(request, (body) => {
          this.comments.push(body.body);
          return { ...body, id: "comment-1", version: 1 };
        }),
      ),
      http.get(`${BASE}/:id/timeline`, () => HttpResponse.json({ items: [], next_cursor: null })),
      http.get(`${BASE}/:id/comments`, () => HttpResponse.json({ items: [], next_cursor: null })),
      http.get(`${BASE}/:id/mentionable`, () => HttpResponse.json({ items: [] })),
      http.get("/api/v1/shares", () => refuse(403, { title: "no" })),
    ];
  }
}

function refuse(status: number, body: Record<string, unknown>): Response {
  return HttpResponse.json(body, { status });
}

function cutShort(answer: Row): Response {
  const half = JSON.stringify(answer).slice(0, 10);
  return new HttpResponse(half, { headers: { "content-type": "application/json" } });
}

function Place() {
  return <p data-testid="place">{useLocation().pathname}</p>;
}

let backend: Backend;
let user: ReturnType<typeof userEvent.setup>;
let queryClient: ReturnType<typeof testQueryClient>;

beforeEach(() => {
  backend = new Backend();
  server.use(...backend.handlers());
  user = userEvent.setup();
  queryClient = testQueryClient();
  useUiStore.getState().clearToasts();
});

function open(documentId: string | null): void {
  renderWithProviders(
    <>
      <FormView entity={ENTITY} documentId={documentId} />
      <Place />
    </>,
    { queryClient },
  );
}

function openStored(docstatus = 0): Row {
  const row = { id: "rec-1", name: "rec-1", customer_name: "Acme", phone: "1", docstatus };
  backend.rows.push({ ...row, version: 1, modified_by: "user-9" });
  open("rec-1");
  return backend.rows[0] as Row;
}

/** The stored record is loaded again, and the form has seen it. */
async function loadAgain(): Promise<void> {
  await act(async () => {
    await queryClient.invalidateQueries({ queryKey: resourceKeys.all });
    // The query tells its readers a moment later.
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

const field = (label: RegExp) => screen.findByLabelText<HTMLInputElement>(label);
const press = async (name: string) => user.click(await screen.findByRole("button", { name }));
const UNANSWERED = /not known whether this went through/;
const CONFLICT = /changed by someone else/;

async function type(label: RegExp, text: string): Promise<void> {
  const input = await field(label);
  await user.clear(input);
  await user.type(input, text);
}

describe("a new record whose answer gets lost", () => {
  it.each(["lost", "cut", "emptied"] as const)(
    "is created once, however often it is saved (%s)",
    async (how) => {
      open(null);
      await type(/Customer name/, "Acme");
      backend.fates = [how, how];
      await press("Save");
      expect(await screen.findByText(UNANSWERED)).toBeInTheDocument();
      await press("Save");
      expect(await screen.findByText(UNANSWERED)).toBeInTheDocument();
      await press("Try again");
      await waitFor(() => expect(screen.getByTestId("place")).toHaveTextContent("/rec-1"));
      expect(backend.rows).toHaveLength(1);
      expect(backend.rows[0]?.version).toBe(1);
    },
  );

  it("takes what was changed afterwards, also a field that was emptied", async () => {
    open(null);
    await type(/Customer name/, "Acme");
    await type(/Phone/, "1");
    backend.fates = ["lost"];
    await press("Save");
    await screen.findByText(UNANSWERED);
    await type(/Customer name/, "Acme Ltd");
    await user.clear(await field(/Phone/));
    await press("Save");
    await waitFor(() => expect(screen.getByTestId("place")).toHaveTextContent("/rec-1"));
    expect(backend.rows).toHaveLength(1);
    expect(backend.rows[0]).toMatchObject({ customer_name: "Acme Ltd", phone: null, version: 3 });
  });

  it("goes on with the same record when bringing it up to date fails too", async () => {
    open(null);
    await type(/Customer name/, "Acme");
    backend.fates = ["lost"];
    await press("Save");
    await screen.findByText(UNANSWERED);
    await type(/Customer name/, "Acme Ltd");
    // The key is refused, the earlier answer comes, and the change to it gets lost.
    backend.fates = [undefined, undefined, "lost"];
    await press("Save");
    await waitFor(() => expect(backend.writes).toBe(4));
    await screen.findByText(UNANSWERED);
    await type(/Customer name/, "Acme Inc");
    await press("Save");
    await waitFor(() => expect(screen.getByTestId("place")).toHaveTextContent("/rec-1"));
    expect(backend.rows).toHaveLength(1);
    expect(backend.rows[0]?.customer_name).toBe("Acme Inc");
  });

  it("leads to the record when a colleague has changed it meanwhile", async () => {
    open(null);
    await type(/Customer name/, "Acme");
    backend.fates = ["lost"];
    await press("Save");
    await screen.findByText(UNANSWERED);
    Object.assign(backend.rows[0] as Row, { phone: "theirs", version: 2, modified_by: "user-2" });
    await type(/Customer name/, "Acme Ltd");
    await press("Try again");
    expect(await screen.findByText(/had already created the record/)).toBeInTheDocument();
    expect(useUiStore.getState().toasts).toEqual([]);
    expect(await field(/Customer name/)).toHaveValue("Acme Ltd");
    expect(backend.rows).toEqual([expect.objectContaining({ customer_name: "Acme" })]);
    // The way there asks about what is not saved, like every other way out.
    await press("Open the record");
    await waitFor(() => expect(screen.getByTestId("place")).toHaveTextContent("/rec-1"));
  });

  it("is created once after an error of the server, whose text is shown", async () => {
    open(null);
    await type(/Customer name/, "Acme");
    backend.fates = ["trouble"];
    await press("Save");
    expect(await screen.findByText("Something went wrong")).toBeInTheDocument();
    await press("Save");
    await waitFor(() => expect(screen.getByTestId("place")).toHaveTextContent("/rec-1"));
    expect(backend.rows).toHaveLength(1);
  });

  it("is created with the newest content when it never arrived", async () => {
    open(null);
    await type(/Customer name/, "Acme");
    backend.fates = ["unsent"];
    await press("Save");
    await screen.findByText(UNANSWERED);
    await type(/Customer name/, "Acme Ltd");
    await press("Save");
    await waitFor(() => expect(screen.getByTestId("place")).toHaveTextContent("/rec-1"));
    expect(backend.rows).toEqual([expect.objectContaining({ customer_name: "Acme Ltd" })]);
    expect(backend.rows[0]?.version).toBe(1);
  });

  it("is let go by Discard: what comes next is another record", async () => {
    open(null);
    await type(/Customer name/, "Acme");
    backend.fates = ["lost"];
    await press("Save");
    await screen.findByText(UNANSWERED);
    await press("Discard");
    await waitFor(() => expect(screen.queryByText(UNANSWERED)).not.toBeInTheDocument());
    await type(/Customer name/, "Globex");
    await press("Save");
    await waitFor(() => expect(screen.getByTestId("place")).toHaveTextContent("/rec-2"));
    expect(backend.rows.map((row) => row.customer_name)).toEqual(["Acme", "Globex"]);
  });
});

describe("a change whose answer gets lost", () => {
  it.each(["lost", "cut"] as const)(
    "is nobody else's: the next one goes on top (%s)",
    async (how) => {
      const row = openStored();
      await type(/Phone/, "2");
      backend.fates = [how];
      await press("Save");
      await screen.findByText(UNANSWERED);
      await type(/Phone/, "3");
      await press("Save");
      await waitFor(() => expect(row.phone).toBe("3"));
      await waitFor(() => expect(screen.queryByText(UNANSWERED)).not.toBeInTheDocument());
      expect(screen.queryByText(CONFLICT)).not.toBeInTheDocument();
      expect(await field(/Phone/)).toHaveValue("3");
    },
  );

  it("keeps the edits made since when the record is loaded again", async () => {
    const row = openStored();
    await type(/Phone/, "2");
    backend.fates = ["lost"];
    await press("Save");
    await screen.findByText(UNANSWERED);
    await type(/Customer name/, "Acme Ltd");
    await loadAgain();
    // Whose change was loaded is not guessed: the next save finds out.
    expect(screen.getByText(UNANSWERED)).toBeInTheDocument();
    expect(screen.queryByText(CONFLICT)).not.toBeInTheDocument();
    expect(await field(/Customer name/)).toHaveValue("Acme Ltd");
    expect(await field(/Phone/)).toHaveValue("2");
    await press("Save");
    await waitFor(() => expect(row).toMatchObject({ customer_name: "Acme Ltd", phone: "2" }));
    await waitFor(() => expect(screen.queryByText(UNANSWERED)).not.toBeInTheDocument());
    expect(screen.queryByText(CONFLICT)).not.toBeInTheDocument();
  });

  it("is over once the stored record is in the form: a colleague's change shows at once", async () => {
    const row = openStored();
    await type(/Phone/, "2");
    backend.fates = ["lost"];
    await press("Save");
    await screen.findByText(UNANSWERED);
    // Taken back by hand, so nothing keeps the stored record out.
    await type(/Phone/, "1");
    await loadAgain();
    await waitFor(async () => expect(await field(/Phone/)).toHaveValue("2"));
    await type(/Phone/, "3");
    Object.assign(row, { phone: "theirs", version: row.version + 1 });
    await loadAgain();
    expect(await screen.findByText(CONFLICT)).toBeInTheDocument();
  });

  it("is not confused with one from the same person's other tab", async () => {
    const row = openStored();
    await type(/Phone/, "2");
    backend.fates = ["unsent"];
    await press("Save");
    await screen.findByText(UNANSWERED);
    Object.assign(row, { phone: "from the other tab", version: 2, modified_by: "user-1" });
    await loadAgain();
    await press("Try again");
    expect(await screen.findByText(CONFLICT)).toBeInTheDocument();
    expect(row.phone).toBe("from the other tab");
    await press("Reload");
    await waitFor(async () => expect(await field(/Phone/)).toHaveValue("from the other tab"));
  });

  it("gives way to what is stored when the edits are discarded", async () => {
    openStored();
    await type(/Phone/, "2");
    backend.fates = ["lost"];
    await press("Save");
    await screen.findByText(UNANSWERED);
    await type(/Phone/, "3");
    await loadAgain();
    await press("Discard");
    await waitFor(async () => expect(await field(/Phone/)).toHaveValue("2"));
    expect(screen.queryByText(CONFLICT)).not.toBeInTheDocument();
  });

  it("stays open through a 503, which says nothing about the first attempt", async () => {
    const row = openStored();
    await type(/Phone/, "2");
    backend.fates = ["lost", "busy"];
    await press("Save");
    await screen.findByText(UNANSWERED);
    await press("Try again");
    await waitFor(() => expect(backend.writes).toBe(2));
    expect(await screen.findByText(UNANSWERED)).toBeInTheDocument();
    await press("Try again");
    await waitFor(() => expect(screen.queryByText(UNANSWERED)).not.toBeInTheDocument());
    expect(row).toMatchObject({ phone: "2", version: 3 });
  });

  it("leaves alone what reaches the form while a save is on its way (an upload, say)", async () => {
    const row = openStored();
    await type(/Customer name/, "Acme Ltd");
    const phone = await field(/Phone/);
    server.events.on("request:start", ({ request }) => {
      if (request.method === "PATCH") fireEvent.change(phone, { target: { value: "2" } });
    });
    await press("Save");
    await waitFor(() => expect(row.customer_name).toBe("Acme Ltd"));
    server.events.removeAllListeners();
    await waitFor(() => expect(screen.getByRole("button", { name: "Save" })).toBeEnabled());
    expect(row.phone).toBe("1");
    expect(phone).toHaveValue("2");
    expect(await screen.findByLabelText("Unsaved changes")).toBeInTheDocument();
  });

  it("does not hide what somebody else changed", async () => {
    const row = openStored();
    await type(/Phone/, "2");
    backend.fates = ["unsent"];
    await press("Save");
    await screen.findByText(UNANSWERED);
    Object.assign(row, { phone: "theirs", version: 2, modified_by: "user-2" });
    await press("Try again");
    expect(await screen.findByText(CONFLICT)).toBeInTheDocument();
    expect(row.phone).toBe("theirs");
  });
});

describe("a change whose answer gets lost on a form that closes since", () => {
  const LATER = /What you changed afterwards is not saved, but it is still here/;

  /** The save is on its way when the right to it goes, and the form hears of that. */
  async function saveAndClose(fate: Fate): Promise<void> {
    await type(/Phone/, "2");
    backend.fates = [fate];
    await press("Save");
    await screen.findByText(UNANSWERED);
    backend.mayWrite = false;
    await loadAgain();
    await waitFor(async () => expect(await field(/Phone/)).toHaveAttribute("readonly"));
    expect(screen.getByTestId("form-lock-reason")).toHaveTextContent("You can read this");
  }

  it("is saved, and says so, when it had gone through", async () => {
    const row = openStored();
    await saveAndClose("lost");
    await press("Try again");
    await waitFor(() => expect(useUiStore.getState().toasts).toHaveLength(1));
    expect(useUiStore.getState().toasts[0]?.title).toBe("Saved");
    expect(screen.queryByText("Unsaved changes")).not.toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(await field(/Phone/)).toHaveValue("2");
    // Asked once more with the same content; no empty change after it.
    expect(backend.writes).toBe(2);
    expect(row).toMatchObject({ phone: "2", version: 3 });
  });

  it("is not saved, and stays there to be copied, when it had never arrived", async () => {
    const row = openStored();
    await saveAndClose("unsent");
    await press("Try again");
    const alert = await screen.findByText(/^Not saved: /);
    expect(alert).toHaveTextContent("You do not have write access.");
    expect(alert).toHaveTextContent("you can copy it");
    expect(await field(/Phone/)).toHaveValue("2");
    expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
    expect(useUiStore.getState().toasts).toEqual([]);
    expect(row).toMatchObject({ phone: "1", version: 1 });
    await press("Discard");
    expect(await field(/Phone/)).toHaveValue("1");
  });

  it("does not pass off as saved what was typed after it", async () => {
    const row = openStored();
    await type(/Phone/, "2");
    backend.fates = ["lost"];
    await press("Save");
    await screen.findByText(UNANSWERED);
    await type(/Phone/, "3");
    backend.mayWrite = false;
    await loadAgain();
    await waitFor(async () => expect(await field(/Phone/)).toHaveAttribute("readonly"));
    await press("Try again");
    expect(await screen.findByText(LATER)).toBeInTheDocument();
    expect(await field(/Phone/)).toHaveValue("3");
    expect(screen.getByText("Unsaved changes")).toBeInTheDocument();
    expect(useUiStore.getState().toasts).toEqual([]);
    expect(row).toMatchObject({ phone: "2", version: 3 });
    await press("Discard");
    expect(await field(/Phone/)).toHaveValue("2");
  });

  it("is settled too when only its field was closed", async () => {
    const row = openStored();
    await type(/Phone/, "2");
    backend.fates = ["lost"];
    await press("Save");
    await screen.findByText(UNANSWERED);
    backend.readOnlyFields = ["phone"];
    await loadAgain();
    await waitFor(async () => expect(await field(/Phone/)).toHaveAttribute("readonly"));
    expect(await field(/Customer name/)).not.toHaveAttribute("readonly");
    await press("Try again");
    await waitFor(() => expect(useUiStore.getState().toasts).toHaveLength(1));
    expect(backend.writes).toBe(2);
    expect(row).toMatchObject({ phone: "2", version: 3 });
  });

  /** The same for a new record: the right to create goes. */
  async function createAndClose(fate: Fate): Promise<void> {
    open(null);
    await type(/Customer name/, "Acme");
    backend.fates = [fate];
    await press("Save");
    await screen.findByText(UNANSWERED);
    backend.mayCreate = false;
    await act(() => queryClient.invalidateQueries({ queryKey: metaKeys.all }));
    await waitFor(async () => expect(await field(/Customer name/)).toHaveAttribute("readonly"));
  }

  it("leads to the new record when that had gone through", async () => {
    await createAndClose("lost");
    await press("Try again");
    await waitFor(() => expect(screen.getByTestId("place")).toHaveTextContent("/rec-1"));
    expect(backend.rows).toHaveLength(1);
    expect(backend.rows[0]).toMatchObject({ customer_name: "Acme", version: 1 });
  });

  it("keeps the text of a new record that had never arrived", async () => {
    await createAndClose("unsent");
    await press("Try again");
    expect(await screen.findByText(/^Not saved: Forbidden/)).toBeInTheDocument();
    expect(await field(/Customer name/)).toHaveValue("Acme");
    expect(backend.rows).toEqual([]);
  });

  it("keeps asking while there is still no answer", async () => {
    openStored();
    await saveAndClose("lost");
    backend.fates = ["lost"];
    await press("Try again");
    await waitFor(() => expect(backend.writes).toBe(2));
    expect(await screen.findByText(UNANSWERED)).toBeInTheDocument();
    await press("Try again");
    await waitFor(() => expect(useUiStore.getState().toasts).toHaveLength(1));
  });
});

describe("two writes at the same moment", () => {
  it.each([
    ["a new record", null],
    ["a stored one", "rec-1"],
  ])("are repeated once, and then offered again (%s)", async (_name, id) => {
    if (id === null) open(null);
    else openStored();
    await type(/Customer name/, "Globex");
    backend.fates = ["collision", "collision"];
    await press("Save");
    expect(await screen.findByText(/Somebody else was saving at the same moment/)).toBeVisible();
    expect(backend.writes).toBe(2);
    expect(screen.queryByText(CONFLICT)).not.toBeInTheDocument();
    await press("Try again");
    await waitFor(() => expect(backend.rows[0]?.customer_name).toBe("Globex"));
    expect(backend.rows).toHaveLength(1);
  });

  it("mean nothing to who submits: it goes through at the second attempt", async () => {
    const row = openStored();
    backend.fates = [undefined, "collision"];
    await press("Submit");
    await press("Submit");
    await waitFor(() => expect(row.docstatus).toBe(1));
    expect(screen.queryByText(CONFLICT)).not.toBeInTheDocument();
  });
});

describe("an action whose answer gets lost", () => {
  async function submitAndLoseAnswer(): Promise<Row> {
    const row = openStored();
    backend.fates = ["lost"];
    await press("Submit");
    await press("Submit");
    await screen.findByText(UNANSWERED);
    return row;
  }

  it("locks the form until the answer is there, so that no edit gets lost", async () => {
    const row = await submitAndLoseAnswer();
    expect(await field(/Phone/)).toHaveAttribute("readonly");
    expect(screen.getByTestId("form-lock-reason")).toHaveTextContent(/last action went through/);
    expect(screen.getByRole("button", { name: "Submit" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();

    await press("Try again");
    expect(await screen.findByTitle("Document state: Submitted")).toBeInTheDocument();
    expect(row.version).toBe(3);
    expect(screen.queryByText(UNANSWERED)).not.toBeInTheDocument();
  });

  it("stays locked when the server is busy at the second attempt", async () => {
    const row = await submitAndLoseAnswer();
    backend.fates = ["busy", "collision", "collision"];
    for (const writes of [2, 4]) {
      await press("Try again");
      await waitFor(() => expect(backend.writes).toBe(writes));
      expect(await screen.findByText(UNANSWERED)).toBeInTheDocument();
      expect(await field(/Phone/)).toHaveAttribute("readonly");
    }
    await press("Try again");
    expect(await screen.findByTitle("Document state: Submitted")).toBeInTheDocument();
    expect(row.version).toBe(3);
  });

  it("still asks for the answer after the record was loaded again", async () => {
    await submitAndLoseAnswer();
    await loadAgain();
    await press("Try again");
    expect(await screen.findByTitle("Document state: Submitted")).toBeInTheDocument();
    expect(screen.queryByText(CONFLICT)).not.toBeInTheDocument();
  });

  it("starts over with the edits made since when nothing was done", async () => {
    const row = openStored();
    backend.fates = ["collision", "collision"];
    await press("Submit");
    await press("Submit");
    await screen.findByText(/Somebody else was saving at the same moment/);
    await type(/Phone/, "2");
    await press("Try again");
    await waitFor(() => expect(row).toMatchObject({ phone: "2", docstatus: 1 }));
  });

  it("posts the reason of a cancellation once, also when that answer gets lost", async () => {
    const row = openStored(1);
    backend.fates = ["lost", undefined, "lost"];
    await press("Cancel");
    await user.type(screen.getByLabelText(/Reason/), "Duplicate");
    await press("Cancel document");
    await screen.findByText(UNANSWERED);
    await press("Try again");
    await waitFor(() => expect(row.docstatus).toBe(2));
    await waitFor(() => expect(backend.writes).toBe(4));
    expect(backend.comments).toEqual(["Duplicate"]);
  });
});
