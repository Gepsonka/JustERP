/**
 * The generic API as a form needs it, over a connection that fails on demand
 * (issues #421, #538).
 *
 * What it refuses, it refuses in the words of the real API: `serverAnswers.json`
 * is recorded from it, and `apps/api/tests/test_form_answers.py` fails when the
 * two drift apart. Like a sales document, a record has a total that the server
 * works out from the rows after every write, whatever was sent for it.
 */
import type { CompiledView, EntityMeta } from "@justerp/engine";
import { http, HttpResponse } from "msw";
import { allFields, type NoWrite, recordRights } from "./rights.js";
import answers from "./serverAnswers.json";

export const ENTITY = "test.Order";
export const BASE = `/api/v1/resource/${ENTITY}`;

export const meta: EntityMeta = {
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
    { name: "discount", type: "decimal", label: "Discount" },
    { name: "kind", type: "select", label: "Kind", options: { choices: ["Retail", "Wholesale"] } },
    { name: "due", type: "date", label: "Due" },
    {
      name: "lines",
      type: "table",
      label: "Lines",
      target: "test.OrderLine",
      options: {
        fields: [
          { name: "item", type: "data", label: "Item" },
          { name: "qty", type: "int", label: "Quantity" },
          { name: "amount", type: "decimal", label: "Amount" },
        ],
      },
    },
    { name: "total", type: "decimal", label: "Total" },
  ],
  views: {},
};

export const formView: CompiledView = {
  key: `${ENTITY}.form`,
  view_type: "form",
  layout: [
    {
      section: { id: "sec", label: "Main", columns: 1 },
      children: meta.fields.map(({ name }) => ({ field: { id: `f_${name}`, field: name } })),
    },
  ],
};

export interface Line {
  id?: string;
  item?: unknown;
  qty?: unknown;
  amount?: unknown;
}
export type Row = Record<string, unknown> & { id: string; version: number };
/**
 * `unsent`: the request never arrives. `lost`: it is carried out, but nobody
 * hears of it. `cut`: the answer breaks off after its headers.
 * `emptied`: it breaks off in them, or something in between empties it.
 */
export type Fate =
  "unsent" | "lost" | "cut" | "emptied" | "collision" | "trouble" | "busy" | "suspended";

interface Refusal {
  status: number;
  body?: Record<string, unknown>;
}

export class WriteBackend {
  rows: Row[] = [];
  comments: unknown[] = [];
  fates: (Fate | undefined)[] = [];
  writes = 0;
  /** The content of the last change that was carried out. */
  lastChange: Record<string, unknown> = {};
  /** What the user may do with the stored records; taken away by a share or a rule. */
  noWrite: NoWrite | null = null;
  /** The role never could change a record: a share lets the user do it, until it goes. */
  writesByShare = false;
  /** The right to read goes as well: for the stored records, or for the whole type. */
  outOfSight: "hidden" | "closed" | null = null;
  readOnlyFields: string[] = [];
  mayCreate = true;
  private lineIds = 0;
  private isKept = true;
  private answers = new Map<string, { body: string; answer: Row; status: number }>();

  private async write(request: Request, status: number, carryOut: (body: Row) => Row | Response) {
    this.writes += 1;
    const fate = this.fates.shift();
    const text = await request.text();
    if (fate === "unsent") return HttpResponse.error();
    if (fate === "trouble") return refuse(500, { title: "Something went wrong" });
    if (fate === "busy") return refuse(503, { title: "Try later" });
    if (fate === "suspended") {
      return refuse(403, { type: "tenant_suspended", title: "Suspended", detail: "Suspended." });
    }
    if (fate === "collision") return refuse(409, { title: "x", details: { retryable: true } });
    const key = request.headers.get("Idempotency-Key");
    const stored = key === null ? undefined : this.answers.get(key);
    if (stored !== undefined && !this.isKept) {
      // Nothing is left to compare the content with.
      return refusal(answers.gone[this.outOfSight ?? "none"].same_again, {
        record: stored.answer.id,
      });
    }
    if (stored !== undefined && stored.body !== text) {
      return refusal(answers.stored.none.other_with_the_key, { key: key ?? "" });
    }
    if (stored !== undefined && this.outOfSight !== null) {
      return refusal(answers.stored[this.outOfSight].same_again);
    }
    const answer = stored?.answer ?? carryOut(JSON.parse(text) as Row);
    if (answer instanceof Response) return answer;
    if (key !== null)
      this.answers.set(key, { body: text, answer: structuredClone(answer), status });
    if (fate === "cut") return cutShort(answer);
    if (fate === "emptied") return new HttpResponse("", { status: 201 });
    return fate === "lost" ? HttpResponse.error() : HttpResponse.json(answer, { status });
  }

  private change(id: unknown, version: number, changes: Record<string, unknown>) {
    // Whoever may not change it is not told either that it has changed.
    const lost = this.outOfSight ?? this.noWrite;
    if (lost !== null) return refusal(answers.stored[lost].change);
    const row = this.rows.find((item) => item.id === id);
    if (row?.version !== version) {
      const { status, body } = answers.stored.none.change_of_an_old_version;
      return refuse(status, { ...body, details: { current_version: row?.version } });
    }
    this.lastChange = changes;
    // The totals over the rows move the version once more.
    return Object.assign(row, this.workOut({ ...row, ...changes }), {
      version: version + 2,
      modified_by: "user-1",
    });
  }

  /** What the server makes of the content of a record: ids and amounts of rows, and the total. */
  private workOut(content: Record<string, unknown>): Record<string, unknown> {
    const lines = Array.isArray(content.lines) ? (content.lines as Line[]) : [];
    const worked = lines.map((line) => ({
      ...line,
      id: line.id ?? `line-${(this.lineIds += 1)}`,
      amount: money(Number(line.qty ?? 0) * PRICE),
    }));
    const total = money(worked.reduce((sum, line) => sum + Number(line.amount), 0));
    const { discount } = content;
    return {
      ...content,
      // The database fills the places up.
      discount: discount === null || discount === undefined ? null : money(Number(discount)),
      lines: worked,
      total,
    };
  }

  /** A record that somebody stored before. */
  add(content: Record<string, unknown>): Row {
    const id = String(content.id);
    const own = { id, name: id, docstatus: 0, version: 1, modified_by: "user-9" };
    const row = { ...own, ...this.workOut(content) };
    this.rows.push(row);
    return row;
  }

  /** Somebody else changes a record. */
  changeByOther(row: Row, changes: Record<string, unknown>): void {
    Object.assign(row, this.workOut({ ...row, ...changes }), {
      version: row.version + 1,
      modified_by: "user-2",
    });
  }

  /** An anonymization: the phone goes from the records, and the stored answers go too. */
  anonymize(): void {
    this.isKept = false;
    for (const row of this.rows) Object.assign(row, { phone: null, version: row.version + 1 });
  }

  handlers() {
    return [
      http.get(`/api/v1/meta/${ENTITY}`, () => {
        if (this.outOfSight === "closed") return refusal(answers.stored.closed.metadata);
        // Metadata knows the roles, but no single record: neither rules nor shares.
        const byRole = this.noWrite !== "role" && !this.writesByShare;
        return HttpResponse.json({
          ...meta,
          caller_rights: { ...meta.caller_rights, create: this.mayCreate, write: byRole },
          caller_read_only_fields: byRole ? this.readOnlyFields : allFields(meta),
        });
      }),
      http.get(`/api/v1/meta/${ENTITY}/views/form`, () => HttpResponse.json(formView)),
      http.get(`${BASE}/:id`, ({ params }) =>
        this.outOfSight === null
          ? HttpResponse.json(this.rows.find((row) => row.id === params.id))
          : refusal(answers.stored[this.outOfSight].read),
      ),
      http.get(`${BASE}/:id/rights`, () => {
        if (this.outOfSight !== null) return refusal(answers.stored[this.outOfSight].rights);
        const rights = recordRights(meta, this.noWrite);
        const closed = [...rights.read_only_fields, ...this.readOnlyFields];
        return HttpResponse.json({ ...rights, read_only_fields: closed });
      }),
      http.post(BASE, ({ request }) =>
        this.write(request, 201, (body) => {
          if (!this.mayCreate) return refusal(answers.new.create);
          const id = `rec-${this.rows.length + 1}`;
          const own = { id, name: id, docstatus: 0, version: 1, modified_by: "user-1" };
          const row = { ...this.workOut(body), ...own };
          this.rows.push(row);
          return row;
        }),
      ),
      http.patch(`${BASE}/:id`, ({ request, params }) =>
        this.write(request, 200, ({ version, ...changes }) =>
          this.change(params.id, version, changes),
        ),
      ),
      http.post(`${BASE}/:id/actions/:action`, ({ request, params }) =>
        this.write(request, 200, ({ version }) =>
          this.change(params.id, version, { docstatus: params.action === "submit" ? 1 : 2 }),
        ),
      ),
      http.post(`${BASE}/:id/comments`, ({ request }) =>
        this.write(request, 201, (body) => {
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

const PRICE = 42.5;
const money = (value: number): string => value.toFixed(2);

function refuse(status: number, body: Record<string, unknown>): Response {
  return HttpResponse.json(body, { status });
}

/** A recorded answer, with the names of this test in it. */
function refusal({ status, body }: Refusal, names: Record<string, string> = {}): Response {
  const text = JSON.stringify(body).replace(
    /\{(\w+)\}/g,
    (_all, name: string) => ({ entity: ENTITY, ...names })[name] ?? name,
  );
  return refuse(status, JSON.parse(text) as Record<string, unknown>);
}

function cutShort(answer: Row): Response {
  const half = JSON.stringify(answer).slice(0, 10);
  return new HttpResponse(half, { headers: { "content-type": "application/json" } });
}
