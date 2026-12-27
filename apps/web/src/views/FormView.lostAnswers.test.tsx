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
import { allFields, type NoWrite, recordRights } from "../test/rights.js";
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

/** The server's words for a repeated request whose record is out of reach. */
const DONE = "This went through the first time, but you can no longer open the record.";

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
  noWrite: NoWrite | null = null;
  readOnlyFields: string[] = [];
  mayCreate = true;
  /** The right to read the stored records is gone, too. */
  outOfSight = false;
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
    if (stored !== undefined && this.outOfSight) {
      return refuse(404, { title: "Not found", detail: DONE, details: { went_through: true } });
    }
    const answer = stored?.answer ?? carryOut(JSON.parse(text) as Row);
    if (answer instanceof Response) return answer;
    if (key !== null) this.answers.set(key, { body: text, answer: { ...answer } });
    if (fate === "cut") return cutShort(answer);
    if (fate === "emptied") return new HttpResponse("", { status: 201 });
    return fate === "lost" ? HttpResponse.error() : HttpResponse.json(answer);
  }

  private change(id: unknown, version: number, changes: Record<string, unknown>) {
    if (this.outOfSight) return refuse(404, { title: "Not found", detail: "Not found." });
    if (this.noWrite !== null) {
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
          caller_rights: {
            ...meta.caller_rights,
            create: this.mayCreate,
            write: this.noWrite !== "role",
          },
          caller_read_only_fields: this.noWrite === "role" ? allFields(meta) : this.readOnlyFields,
        }),
      ),
      http.get(`/api/v1/meta/${ENTITY}/views/form`, () => HttpResponse.json(formView)),
      http.get(`${BASE}/:id`, ({ params }) =>
        this.outOfSight
          ? refuse(404, { title: "Not found", detail: "Not found." })
          : HttpResponse.json(this.rows.find((row) => row.id === params.id)),
      ),
      http.get(`${BASE}/:id/rights`, () => {
        if (this.outOfSight) return refuse(404, { title: "Not found", detail: "Not found." });
        const rights = recordRights(meta, this.noWrite);
        const closed = [...rights.read_only_fields, ...this.readOnlyFields];
        return HttpResponse.json({ ...rights, read_only_fields: closed });
      }),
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
  // A stored record opens as soon as its rights are known.
  await waitFor(async () => expect(await field(label)).not.toHaveAttribute("readonly"));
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
  it("is taken back by emptying the field again", async () => {
    const row = openStored();
    row.phone = null;
    await loadAgain();
    await waitFor(async () => expect(await field(/Phone/)).toHaveValue(""));
    await type(/Phone/, "2");
    await type(/Customer name/, "Acme Ltd");
    backend.fates = ["lost"];
    await press("Save");
    await screen.findByText(UNANSWERED);
    await user.clear(await field(/Phone/));
    await press("Save");
    await waitFor(() => expect(useUiStore.getState().toasts).toHaveLength(1));
    expect(row).toMatchObject({ customer_name: "Acme Ltd", phone: null });
    expect(await field(/Phone/)).toHaveValue("");
  });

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

/**
 * Every way in which a save without an answer and a lost right can meet. Four
 * times the next fault was in a combination that nobody had written down.
 */
describe("a save without an answer, and then the right is gone", () => {
  const LATER = /What you changed afterwards is not saved, but it is still here/;
  const OUT_OF_SIGHT = /you can no longer open this record. What you changed afterwards is not/;
  const REFUSED = /^Not saved: .* What you typed is still here, so you can copy it/;
  type Typed = "nothing" | "the same field" | "another field";
  type End = "saved" | "later" | "refused";

  /** The first save has phone 1; this is what the form has after it. */
  const AFTER: Record<Typed, Record<string, string>> = {
    nothing: { customer_name: "Acme", phone: "1" },
    "the same field": { customer_name: "Acme", phone: "2" },
    "another field": { customer_name: "Acme Ltd", phone: "1" },
  };
  const FIRST = AFTER.nothing;

  async function typeMore(typed: Typed): Promise<void> {
    if (typed === "the same field") await type(/Phone/, "2");
    if (typed === "another field") await type(/Customer name/, "Acme Ltd");
  }
  async function expectForm(values: Record<string, string | null>): Promise<void> {
    await waitFor(async () => expect(await field(/Phone/)).toHaveValue(values.phone ?? ""));
    expect(await field(/Customer name/)).toHaveValue(values.customer_name ?? "");
  }
  async function expectMessage(end: End): Promise<void> {
    if (end === "saved") {
      await waitFor(() => expect(useUiStore.getState().toasts).toHaveLength(1));
      expect(useUiStore.getState().toasts[0]?.title).toBe("Saved");
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
      return;
    }
    expect(await screen.findByText(end === "later" ? LATER : REFUSED)).toBeInTheDocument();
    expect(screen.getAllByRole("alert")).toHaveLength(1);
    expect(useUiStore.getState().toasts).toEqual([]);
  }

  const typings: Typed[] = ["nothing", "the same field", "another field"];
  const both = [true, false];
  const word = (yes: boolean, text: string) => (yes ? text : `not ${text}`);

  describe("of a stored record", () => {
    const causes: NoWrite[] = ["rule", "share", "role"];
    const cases = causes.flatMap((cause) =>
      both.flatMap((arrived) =>
        typings.flatMap((typed) =>
          both.map((heard) => {
            const end: End = !arrived ? "refused" : typed === "nothing" ? "saved" : "later";
            const name = `${cause}, ${word(arrived, "arrived")}, ${typed} typed, ${word(heard, "heard")}: ${end}`;
            return { name, cause, arrived, typed, heard, end };
          }),
        ),
      ),
    );

    it.each(cases)("$name", async ({ cause, arrived, typed, heard, end }) => {
      const before = { customer_name: "Acme", phone: "0" };
      const row = { id: "rec-1", name: "rec-1", ...before, docstatus: 0, version: 1 };
      backend.rows.push(row);
      open("rec-1");
      await type(/Phone/, "1");
      backend.fates = [arrived ? "lost" : "unsent"];
      await press("Save");
      await screen.findByText(UNANSWERED);
      await typeMore(typed);
      backend.noWrite = cause;
      if (heard) {
        await loadAgain();
        await waitFor(async () => expect(await field(/Phone/)).toHaveAttribute("readonly"));
      }
      await press("Try again");
      await expectMessage(end);

      expect(backend.rows).toEqual([expect.objectContaining(arrived ? FIRST : before)]);
      expect(row.version).toBe(arrived ? 3 : 1);
      await expectForm(AFTER[typed]);
      // The refusal has told the form, too.
      expect(await screen.findByTestId("form-lock-reason")).toHaveTextContent("You can read this");
      if (end === "saved") {
        expect(screen.queryByText("Unsaved changes")).not.toBeInTheDocument();
        expect(screen.getByRole("button", { name: "Discard" })).toBeDisabled();
        return;
      }
      expect(screen.getByText("Unsaved changes")).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
      await press("Discard");
      await expectForm(arrived ? FIRST : before);
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
      expect(screen.queryByText("Unsaved changes")).not.toBeInTheDocument();
    });
  });

  /** The right to read goes as well: the server tells that it was saved, and no more. */
  describe("of a record that can no longer be opened", () => {
    const cases = both.flatMap((arrived) =>
      typings.flatMap((typed) =>
        both.map((heard) => {
          const end = !arrived ? "refused" : typed === "nothing" ? "saved" : "later";
          const name = `${word(arrived, "arrived")}, ${typed} typed, ${word(heard, "heard")}: ${end}`;
          return { name, arrived, typed, heard, end };
        }),
      ),
    );

    it.each(cases)("a stored one, $name", async ({ arrived, typed, heard, end }) => {
      const row = { id: "rec-1", name: "rec-1", customer_name: "Acme", phone: "0", docstatus: 0 };
      backend.rows.push({ ...row, version: 1 });
      open("rec-1");
      await type(/Phone/, "1");
      backend.fates = [arrived ? "lost" : "unsent"];
      await press("Save");
      await screen.findByText(UNANSWERED);
      await typeMore(typed);
      backend.outOfSight = true;
      if (heard) {
        await loadAgain();
        expect(await screen.findByText(/^Could not load this record\./)).toBeInTheDocument();
      }
      await press("Try again");
      if (end === "saved") {
        await waitFor(() => expect(useUiStore.getState().toasts).toHaveLength(1));
        expect(useUiStore.getState().toasts[0]).toMatchObject({
          title: "Saved, but you can no longer open this record.",
          stays: true,
        });
        expect(await screen.findByText(/^Could not load this record\./)).toBeInTheDocument();
        expect(screen.queryByText("Unsaved changes")).not.toBeInTheDocument();
        // It goes, unless the form had kept what was typed before anybody knew.
        if (!heard) expect(screen.queryByLabelText(/Phone/)).not.toBeInTheDocument();
      } else {
        const text = end === "later" ? OUT_OF_SIGHT : REFUSED;
        expect(await screen.findByText(text)).toBeInTheDocument();
        expect(useUiStore.getState().toasts).toEqual([]);
        await expectForm(AFTER[typed]);
        expect(screen.getByText("Unsaved changes")).toBeInTheDocument();
        // Again, and it is still the same answer: nothing is done twice.
        await press("Save");
        expect(await screen.findByText(text)).toBeInTheDocument();
      }
      expect(backend.rows).toEqual([expect.objectContaining({ phone: arrived ? "1" : "0" })]);
      expect(backend.rows[0]?.version).toBe(arrived ? 3 : 1);
    });

    it.each(typings)("a new one, arrived, %s typed", async (typed) => {
      open(null);
      await type(/Customer name/, "Acme");
      await type(/Phone/, "1");
      backend.fates = ["lost"];
      await press("Save");
      await screen.findByText(UNANSWERED);
      await typeMore(typed);
      backend.outOfSight = true;
      await press("Try again");
      if (typed === "nothing") {
        await waitFor(() => expect(useUiStore.getState().toasts).toHaveLength(1));
        expect(useUiStore.getState().toasts[0]?.title).toMatch(/^Saved, but you can no longer/);
        await expectForm({ customer_name: null, phone: null });
      } else {
        expect(await screen.findByText(OUT_OF_SIGHT)).toBeInTheDocument();
        await expectForm(AFTER[typed]);
        expect(screen.queryByRole("button", { name: "Open the record" })).not.toBeInTheDocument();
        await press("Save");
        await screen.findByText(OUT_OF_SIGHT);
      }
      expect(backend.rows).toEqual([expect.objectContaining(FIRST)]);
    });

    it("an action, too", async () => {
      openStored();
      backend.fates = ["lost"];
      await press("Submit");
      await press("Submit");
      await screen.findByText(UNANSWERED);
      backend.outOfSight = true;
      await press("Try again");
      await waitFor(() => expect(useUiStore.getState().toasts).toHaveLength(1));
      expect(useUiStore.getState().toasts[0]?.title).toBe(DONE);
      expect(await screen.findByText("Could not load this record.")).toBeInTheDocument();
      expect(backend.rows[0]?.docstatus).toBe(1);
    });
  });

  describe("of a new record", () => {
    /** `create`: only that right goes, so what turns out to exist may still be changed. */
    type Cause = "rule" | "role" | "create";
    const causes: Cause[] = ["rule", "role", "create"];

    function endOf(cause: Cause, arrived: boolean, typed: Typed, heard: boolean): End {
      // A rule for records says nothing about making one.
      if (!arrived) return cause === "rule" ? "saved" : "refused";
      if (typed === "nothing") return "saved";
      return cause === "create" && !heard ? "saved" : "later";
    }
    const cases = causes.flatMap((cause) =>
      both.flatMap((arrived) =>
        typings.flatMap((typed) =>
          // The form of a new record has nobody to hear of a rule from.
          (cause === "rule" ? [false] : both).map((heard) => {
            const end = endOf(cause, arrived, typed, heard);
            const name = `${cause}, ${word(arrived, "arrived")}, ${typed} typed, ${word(heard, "heard")}: ${end}`;
            return { name, cause, arrived, typed, heard, end };
          }),
        ),
      ),
    );

    it.each(cases)("$name", async ({ cause, arrived, typed, heard, end }) => {
      open(null);
      await type(/Customer name/, "Acme");
      await type(/Phone/, "1");
      backend.fates = [arrived ? "lost" : "unsent"];
      await press("Save");
      await screen.findByText(UNANSWERED);
      await typeMore(typed);
      backend.noWrite = cause === "create" ? null : cause;
      backend.mayCreate = cause === "rule";
      if (heard) {
        await act(() => queryClient.invalidateQueries({ queryKey: metaKeys.all }));
        await waitFor(async () => expect(await field(/Phone/)).toHaveAttribute("readonly"));
      }
      await press("Try again");
      await expectMessage(end);

      if (end === "refused") expect(backend.rows).toEqual([]);
      else {
        const stored = end === "later" ? FIRST : AFTER[typed];
        expect(backend.rows).toEqual([expect.objectContaining(stored)]);
      }
      if (end === "saved") {
        await waitFor(() => expect(screen.getByTestId("place")).toHaveTextContent("/rec-1"));
        return;
      }
      await expectForm(AFTER[typed]);
      if (end === "later") {
        await press("Open the record");
        await waitFor(() => expect(screen.getByTestId("place")).toHaveTextContent("/rec-1"));
        return;
      }
      await press("Discard");
      await expectForm({ customer_name: null, phone: null });
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    });
  });
});

describe("a change whose answer gets lost on a form that closes since", () => {
  /** The save is on its way when the right to it goes, and the form hears of that. */
  async function saveAndClose(fate: Fate): Promise<void> {
    await type(/Phone/, "2");
    backend.fates = [fate];
    await press("Save");
    await screen.findByText(UNANSWERED);
    backend.noWrite = "share";
    await loadAgain();
    await waitFor(async () => expect(await field(/Phone/)).toHaveAttribute("readonly"));
    expect(screen.getByTestId("form-lock-reason")).toHaveTextContent("You can read this");
  }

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

  it("says it, too, when the answer to what was typed later got lost as well", async () => {
    const row = openStored();
    await type(/Phone/, "2");
    backend.fates = ["lost"];
    await press("Save");
    await screen.findByText(UNANSWERED);
    await type(/Phone/, "3");
    // The key is used, the first save is found, and the second never arrives.
    backend.fates = [undefined, undefined, "unsent"];
    await press("Save");
    await waitFor(() => expect(backend.writes).toBe(4));
    await screen.findByText(UNANSWERED);
    backend.noWrite = "share";
    await loadAgain();
    await waitFor(async () => expect(await field(/Phone/)).toHaveAttribute("readonly"));
    await press("Try again");
    expect(await screen.findByText(/^Not saved: /)).toBeInTheDocument();
    expect(await field(/Phone/)).toHaveValue("3");
    await press("Discard");
    expect(await field(/Phone/)).toHaveValue("2");
    expect(row.phone).toBe("2");
  });

  it("does not call text saved whose field closed before it was sent", async () => {
    const row = openStored();
    await type(/Phone/, "2");
    backend.readOnlyFields = ["phone"];
    await loadAgain();
    await waitFor(async () => expect(await field(/Phone/)).toHaveAttribute("readonly"));
    await type(/Customer name/, "Acme Ltd");
    await press("Save");
    expect(await screen.findByText(/^Saved, except for Phone: /)).toBeInTheDocument();
    expect(useUiStore.getState().toasts).toEqual([]);
    expect(row).toMatchObject({ customer_name: "Acme Ltd", phone: "1" });
    expect(await field(/Phone/)).toHaveValue("2");
    await press("Discard");
    expect(await field(/Phone/)).toHaveValue("1");
    expect(await field(/Customer name/)).toHaveValue("Acme Ltd");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("does not do so in a new record either, and makes no second one", async () => {
    open(null);
    await type(/Customer name/, "Acme");
    await type(/Phone/, "2");
    backend.readOnlyFields = ["phone"];
    await act(() => queryClient.invalidateQueries({ queryKey: metaKeys.all }));
    await waitFor(async () => expect(await field(/Phone/)).toHaveAttribute("readonly"));
    await press("Save");
    expect(await screen.findByText(/^Saved, except for Phone: /)).toBeInTheDocument();
    await type(/Customer name/, "Acme Ltd");
    await press("Save");
    expect(await screen.findByRole("button", { name: "Open the record" })).toBeInTheDocument();
    expect(await field(/Phone/)).toHaveValue("2");
    expect(backend.rows).toHaveLength(1);
  });

  it("keeps the focus on the page when the answer comes to a locked form", async () => {
    openStored();
    await saveAndClose("lost");
    await press("Try again");
    await waitFor(() => expect(useUiStore.getState().toasts).toHaveLength(1));
    expect(document.getElementById("form-document-status")).toHaveFocus();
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
