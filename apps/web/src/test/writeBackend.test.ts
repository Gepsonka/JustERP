/**
 * The stub answers as the real API did when `serverAnswers.json` was recorded.
 * `apps/api/tests/test_form_answers.py` asks the real one the same questions.
 */
import { beforeEach, expect, it } from "vitest";
import { server } from "./msw/server.js";
import { allFields } from "./rights.js";
import answers from "./serverAnswers.json";
import { BASE, ENTITY, type Line, meta, WriteBackend } from "./writeBackend.js";

let backend: WriteBackend;
beforeEach(() => {
  backend = new WriteBackend();
  server.use(...backend.handlers());
});

interface Told {
  status: number;
  body?: unknown;
}
interface Answer {
  told: Told;
  json: Record<string, unknown>;
}

async function ask(method: string, path: string, content?: object, key?: string): Promise<Answer> {
  const response = await fetch(path, {
    method,
    ...(content === undefined ? {} : { body: JSON.stringify(content) }),
    headers: key === undefined ? {} : { "Idempotency-Key": key },
  });
  const text = await response.text();
  const names = text.replaceAll(ENTITY, "{entity}").replaceAll("key-1", "{key}");
  const body = response.ok ? {} : { body: JSON.parse(names) as unknown };
  return {
    told: { status: response.status, ...body },
    json: JSON.parse(text) as Record<string, unknown>,
  };
}
const listed = (names: unknown) =>
  JSON.stringify(names) === JSON.stringify(allFields(meta)) ? "every" : names;

const CAUSES = ["none", "rule", "share", "role", "hidden", "closed"] as const;

it.each(CAUSES)("a stored record, %s lost", async (cause) => {
  const path = `${BASE}/rec-1`;
  backend.writesByShare = cause === "share";
  backend.add({ id: "rec-1", customer_name: "Acme" });
  await ask("PATCH", path, { phone: "first", version: 1 }, "key-1");
  if (cause === "hidden" || cause === "closed") backend.outOfSight = cause;
  else backend.noWrite = cause === "none" ? null : cause;

  const same = await ask("PATCH", path, { phone: "first", version: 1 }, "key-1");
  const other = await ask("PATCH", path, { phone: "second", version: 1 }, "key-1");
  const { told: toldRights, json: rights } = await ask("GET", `${path}/rights`);
  const { told: toldMeta, json: known } = await ask("GET", `/api/v1/meta/${ENTITY}`);
  expect({
    rights:
      toldRights.body === undefined
        ? { write: rights.write, read_only_fields: listed(rights.read_only_fields) }
        : toldRights,
    metadata:
      toldMeta.body === undefined
        ? {
            write: (known.caller_rights as Record<string, unknown>).write,
            caller_read_only_fields: listed(known.caller_read_only_fields),
          }
        : toldMeta,
    read: (await ask("GET", path)).told,
    same_again: same.told,
    other_with_the_key: other.told,
    change_of_an_old_version: (await ask("PATCH", path, { phone: "x", version: 1 })).told,
    change: (await ask("PATCH", path, { phone: "second", version: 3 })).told,
  }).toEqual(answers.stored[cause]);
});

it("a new record", async () => {
  await ask("POST", BASE, { phone: "first" }, "key-1");
  backend.mayCreate = false;
  expect({
    same_again: (await ask("POST", BASE, { phone: "first" }, "key-1")).told,
    other_with_the_key: (await ask("POST", BASE, { phone: "second" }, "key-1")).told,
    create: (await ask("POST", BASE, { phone: "second" })).told,
  }).toEqual(answers.new);
});

it.each(["none", "hidden", "closed"] as const)("one no longer kept, %s lost", async (cause) => {
  const path = `${BASE}/rec-1`;
  backend.add({ id: "rec-1", customer_name: "Acme" });
  await ask("PATCH", path, { phone: "first", version: 1 }, "key-1");
  backend.anonymize();
  backend.outOfSight = cause === "none" ? null : cause;
  const named = ({ told }: Answer): unknown =>
    JSON.parse(JSON.stringify(told).replaceAll("rec-1", "{record}"));
  expect({
    same_again: named(await ask("PATCH", path, { phone: "first", version: 1 }, "key-1")),
    other_with_the_key: named(await ask("PATCH", path, { phone: "second", version: 1 }, "key-1")),
    change_of_the_version_it_made: named(await ask("PATCH", path, { phone: "x", version: 3 })),
  }).toEqual(answers.gone[cause]);
});

it("rows keep their ids and the order in which they are sent", async () => {
  const { before, sent, after } = answers.rows;
  backend.add({ id: "rec-1", lines: before.map((id) => ({ id })) });
  const lines = sent.map((id) => (id === "without id" ? {} : { id }));
  const { json } = await ask("PATCH", `${BASE}/rec-1`, { version: 1, lines });
  const ids = (json.lines as Line[]).map(({ id }) => (before.includes(id ?? "") ? id : "new"));
  expect(ids).toEqual(after);
});
