/**
 * Every way in which a save without an answer can go on (#421, #538): what had
 * arrived, what was typed since, and which right is gone. Five times the next
 * fault was in a combination that nobody had written down.
 *
 * Each case looks at both ends: what is stored, and what the form shows.
 */
import { metaKeys, useUiStore } from "@justerp/engine";
import { act, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import {
  backend,
  CONFLICT,
  field,
  loadAgain,
  open,
  openStored,
  press,
  queryClient,
  start,
  type,
  UNANSWERED,
  user,
} from "../test/lostAnswers.js";
import type { NoWrite } from "../test/rights.js";
import type { Line, Row } from "../test/writeBackend.js";

beforeEach(start);

// ---------------------------------------------------------------------------
// What is in a record, stored or in the form
// ---------------------------------------------------------------------------
interface Content {
  customer_name: string;
  phone: string;
  discount: number | null;
  kind: string;
  due: string;
  /** Item and quantity. */
  lines: [string, string][];
  total: number | null;
}
const text = (value: unknown): string => (typeof value === "string" ? value : "");
const number = (value: unknown): number | null =>
  text(value) === "" ? null : Number(text(value).replace(/[^\d.-]/g, ""));

function contentOf(row: Row | undefined): Content | null {
  if (row === undefined) return null;
  return {
    customer_name: text(row.customer_name),
    phone: text(row.phone),
    discount: number(row.discount),
    kind: text(row.kind),
    due: text(row.due),
    lines: (row.lines as Line[]).map(({ item, qty }) => [text(item), String(qty)]),
    total: number(row.total),
  };
}

/** What a field shows, open or closed. */
function shown(element: Element | null): string {
  const input = element?.matches("input") ? element : element?.querySelector("input");
  const said = input instanceof HTMLInputElement ? input.value : (element?.textContent ?? "");
  return said === "—" ? "" : said.trim();
}
function contentOfForm(): Content {
  const input = (label: string) => shown(screen.getByLabelText(label));
  const [, month, day, year] = /(\d+)\/(\d+)\/(\d{4})/.exec(input("Due")) ?? [];
  const lines = [...document.querySelectorAll("[data-row]")].map((row): [string, string] => [
    shown(row.querySelector("[data-cell=item]")),
    shown(row.querySelector("[data-cell=qty]")),
  ]);
  return {
    customer_name: input("Customer name *"),
    phone: input("Phone"),
    discount: number(input("Discount")),
    kind: input("Kind").replace(/^Select.*/, ""),
    due: year === undefined ? "" : [year, month?.padStart(2, "0"), day?.padStart(2, "0")].join("-"),
    // One more empty row may be on offer.
    lines: lines.filter(([item, qty]) => item !== "" || qty !== ""),
    total: number(input("Total")),
  };
}
const expectForm = (content: Content) => waitFor(() => expect(contentOfForm()).toEqual(content));

const PRICE = 42.5;
/** With the total that the server works out. */
function worked(content: Content): Content {
  const total = content.lines.reduce((sum, [, qty]) => sum + Number(qty) * PRICE, 0);
  return { ...content, total };
}

const BEFORE = worked({
  customer_name: "Acme",
  phone: "0",
  discount: 1,
  kind: "Retail",
  due: "2026-12-20",
  lines: [
    ["Bolt", "4"],
    ["Nut", "1"],
  ],
  total: null,
});
/** The first save, whose answer gets lost. */
const FIRST = worked({
  ...BEFORE,
  phone: "1",
  lines: [
    ["Bolt", "5"],
    ["Nut", "1"],
  ],
});
const NEW = worked({ ...FIRST, discount: null, kind: "", due: "", lines: [["Bolt", "5"]] });
const EMPTY: Content = { ...NEW, customer_name: "", phone: "", lines: [], total: null };

// ---------------------------------------------------------------------------
// What is typed after it
// ---------------------------------------------------------------------------
interface Typing {
  type: () => Promise<void>;
  /** What the form has then. */
  to: (content: Content) => Partial<Content>;
}
async function chooseForRow(row: number, name: RegExp): Promise<void> {
  await press(`Actions for row ${row}`);
  await user.click(await screen.findByRole("menuitem", { name }));
}
async function addRow(item: string, qty: string): Promise<void> {
  await press("Add row");
  const row = contentOfForm().lines.length + 1;
  await user.type(await screen.findByLabelText(`Item row ${row}`), item);
  await user.type(screen.getByLabelText(`Quantity row ${row}`), qty);
}
const NOTHING: Typing = { type: () => Promise.resolve(), to: () => ({}) };
const PHONE: Typing = { type: () => type(/^Phone/, "2"), to: () => ({ phone: "2" }) };
const ROW: Typing = {
  type: () => type(/^Quantity row 1$/, "3"),
  to: ({ lines: [[item] = [""], ...rest] }) => ({ lines: [[item, "3"], ...rest] }),
};
const TYPINGS: Record<string, Typing> = {
  nothing: NOTHING,
  "the same field": PHONE,
  "the old text again": { type: () => type(/^Phone/, "0"), to: () => ({ phone: "0" }) },
  "another field": {
    type: () => type(/^Customer name/, "Acme Ltd"),
    to: () => ({ customer_name: "Acme Ltd" }),
  },
  "a number": { type: () => type(/^Discount/, "2.5"), to: () => ({ discount: 2.5 }) },
  "a choice": {
    type: async () => {
      await user.click(await field(/^Kind/));
      await user.click(await screen.findByRole("option", { name: "Wholesale" }));
    },
    to: () => ({ kind: "Wholesale" }),
  },
  "a date": {
    type: async () => {
      await user.click(await field(/^Due/));
      await user.click(await screen.findByRole("button", { name: /December 31st, 2026/ }));
    },
    to: () => ({ due: "2026-12-31" }),
  },
  "a row": ROW,
  "a new row": {
    type: () => addRow("Screw", "2"),
    to: ({ lines }) => ({ lines: [...lines, ["Screw", "2"]] }),
  },
  "a row removed": {
    type: () => chooseForRow(1, /^Remove/),
    to: ({ lines }) => ({ lines: lines.slice(1) }),
  },
  "a row moved": {
    type: () => chooseForRow(1, /^Move down/),
    to: ({ lines: [first, second, ...rest] }) => ({
      lines: [second, first, ...rest].filter((line) => line !== undefined),
    }),
  },
};
/** Those that go different ways in the code. */
const SOME = ["nothing", "the same field", "a number", "a row", "a new row", "a row removed"];

// ---------------------------------------------------------------------------
// What comes of it
// ---------------------------------------------------------------------------
type Cause = "none" | NoWrite;
const CAUSES: Cause[] = ["none", "rule", "share", "role"];
type Button = "Save" | "Try again";
/** Everything is stored; the first save is, but not the rest; nothing is. */
type End = "saved" | "later" | "refused";

const LATER = /What you changed afterwards is not saved, but it is still here/;
const REFUSED =
  /^Not saved: You do not have (write|create) access .* What you typed is still here, so you can copy it/;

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
const expectUnsaved = (is: boolean) =>
  waitFor(() => expect(screen.queryAllByText("Unsaved changes")).toHaveLength(is ? 1 : 0));

const both = [true, false];
const word = (yes: boolean, what: string) => (yes ? what : `not ${what}`);

function openRecord(cause: Cause, content: Content): Row {
  backend.writesByShare = cause === "share";
  const { lines, total: _total, ...fields } = content;
  const row = backend.add({
    id: "rec-1",
    ...fields,
    phone: fields.phone === "" ? null : fields.phone,
    discount: "1.00",
    lines: lines.map(([item, qty]) => ({ item, qty: Number(qty) })),
  });
  open("rec-1");
  return row;
}
/** Somebody opens the stored record, and changes a field and a row of it. */
async function openAndChange(cause: Cause): Promise<Row> {
  const row = openRecord(cause, BEFORE);
  await type(/^Phone/, "1");
  await type(/^Quantity row 1$/, "5");
  return row;
}
async function save(fate: "lost" | "unsent"): Promise<void> {
  backend.fates = [fate];
  await press("Save");
  await screen.findByText(UNANSWERED);
}
async function takeAway(cause: Cause, heard: boolean): Promise<void> {
  backend.noWrite = cause === "none" ? null : cause;
  if (!heard) return;
  await loadAgain();
  if (cause !== "none") {
    await waitFor(async () => expect(await field(/^Phone/)).toHaveAttribute("readonly"));
  }
}

describe("a save without an answer, of a stored record", () => {
  const cases = CAUSES.flatMap((cause) =>
    (cause === "none" ? Object.keys(TYPINGS) : SOME).flatMap((typed) =>
      both.flatMap((arrived) =>
        both.flatMap((heard) => {
          // A form that is closed offers no "Save", and an open one does the same for both.
          const buttons: Button[] = cause === "none" ? ["Save", "Try again"] : ["Try again"];
          const lost: End = !arrived ? "refused" : typed === "nothing" ? "saved" : "later";
          const end = cause === "none" ? "saved" : lost;
          return buttons.map((button) => {
            const how = `${word(arrived, "arrived")}, ${word(heard, "heard")}`;
            const name = `${cause} lost, ${how}, ${typed} typed, ${button}: ${end}`;
            return { name, cause, typed, arrived, heard, button, end };
          });
        }),
      ),
    ),
  );

  it.each(cases)("$name", async ({ cause, typed, arrived, heard, button, end }) => {
    const { type: typeMore, to } = TYPINGS[typed] ?? NOTHING;
    const typedContent = { ...FIRST, ...to(FIRST) };
    const row = await openAndChange(cause);
    await save(arrived ? "lost" : "unsent");
    await typeMore();
    await takeAway(cause, heard);
    await press(button);
    await expectMessage(end);

    const stored = { saved: worked(typedContent), later: FIRST, refused: BEFORE }[end];
    expect(backend.rows.map(contentOf)).toEqual([stored]);
    const writesDone =
      (arrived ? 1 : 0) + (end === "saved" && !(arrived && typed === "nothing") ? 1 : 0);
    expect(row.version).toBe(1 + 2 * writesDone);
    // The total is what the server made of it, however much was typed since.
    await expectForm({ ...typedContent, total: stored.total });
    await expectUnsaved(end !== "saved");
    if (cause !== "none") {
      // The refusal has told the form, too.
      expect(await screen.findByTestId("form-lock-reason")).toHaveTextContent("You can read this");
    }
    if (end === "saved") {
      // On top of the first save goes what it made of the total, not the one before.
      if (arrived && typed !== "nothing") {
        expect(number(backend.lastChange.total)).toBe(FIRST.total);
      }
      expect(screen.getByRole("button", { name: "Discard" })).toBeDisabled();
      return;
    }
    expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
    await press("Discard");
    await expectForm(stored);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    await expectUnsaved(false);
  });
});

describe("two saves without an answer in a row", () => {
  /** What becomes of the second one, which has the row at 3. */
  type Second = "arrives" | "does not arrive" | "finds the first one, and does not arrive";
  const cases = CAUSES.flatMap((cause) =>
    both.flatMap((firstArrived) =>
      (firstArrived
        ? (["arrives", "does not arrive", "finds the first one, and does not arrive"] as const)
        : (["arrives", "does not arrive"] as const)
      ).flatMap((second: Second) =>
        ["nothing", "the same field"].map((typed) => {
          const isLate = typed !== "nothing";
          let end: End = "saved";
          if (cause !== "none") {
            if (second === "arrives") end = isLate ? "later" : "saved";
            // Found at the last attempt; what was found before was said before.
            else end = firstArrived && second === "does not arrive" ? "later" : "refused";
          }
          const name = `${cause} lost, the first ${word(firstArrived, "arrived")}, the second ${second}, ${typed} typed: ${end}`;
          return { name, cause, firstArrived, second, typed, end };
        }),
      ),
    ),
  );

  it.each(cases)("$name", async ({ cause, firstArrived, second, typed, end }) => {
    await openAndChange(cause);
    await save(firstArrived ? "lost" : "unsent");
    await ROW.type();
    const secondContent = { ...FIRST, ...ROW.to(FIRST) };
    const finds = firstArrived && second !== "does not arrive";
    const last = second === "arrives" ? "lost" : "unsent";
    // The key is used, and the first save is found, before the second is sent.
    backend.fates = finds ? [undefined, undefined, last] : [last];
    const writes = backend.writes + backend.fates.length;
    await press("Save");
    await waitFor(() => expect(backend.writes).toBe(writes));
    await screen.findByText(UNANSWERED);

    const { type: typeMore, to } = TYPINGS[typed] ?? NOTHING;
    await typeMore();
    const typedContent = { ...secondContent, ...to(secondContent) };
    await takeAway(cause, false);
    await press("Try again");
    await expectMessage(end);

    const known = firstArrived ? FIRST : BEFORE;
    const stored =
      cause === "none"
        ? worked(typedContent)
        : second === "arrives"
          ? worked(secondContent)
          : known;
    expect(backend.rows.map(contentOf)).toEqual([stored]);
    await expectForm({ ...typedContent, total: stored.total });
    await expectUnsaved(end !== "saved");
    if (end === "saved") return;
    await press("Discard");
    await expectForm(stored);
  });
});

describe("a save without an answer, and a colleague's change", () => {
  const cases = CAUSES.flatMap((cause) =>
    both.flatMap((arrived) =>
      ["nothing", "a row"].map((typed) => {
        const isSettled = arrived && typed === "nothing";
        const refused = cause === "none" ? "conflict" : arrived ? "later" : "refused";
        const end: End | "conflict" = isSettled ? "saved" : refused;
        const name = `${cause} lost, ${word(arrived, "arrived")}, ${typed} typed: ${end}`;
        return { name, cause, arrived, typed, end };
      }),
    ),
  );

  it.each(cases)("$name", async ({ cause, arrived, typed, end }) => {
    const row = await openAndChange(cause);
    await save(arrived ? "lost" : "unsent");
    const { type: typeMore, to } = TYPINGS[typed] ?? NOTHING;
    await typeMore();
    backend.changeByOther(row, { customer_name: "Theirs", lines: [{ item: "Washer", qty: 9 }] });
    const theirs = contentOf(row) as Content;
    await takeAway(cause, false);
    await press("Try again");
    if (end === "conflict") expect(await screen.findByText(CONFLICT)).toBeInTheDocument();
    else await expectMessage(end);
    // Never written over, and never taken for the user's own.
    expect(contentOf(row)).toEqual(theirs);
    const typedContent = { ...FIRST, ...to(FIRST) };
    await expectForm({ ...typedContent, total: (arrived ? FIRST : BEFORE).total });

    await loadAgain();
    if (end !== "saved") {
      await expectUnsaved(true);
      await press("Discard");
    }
    await expectForm(theirs);
    expect(contentOf(row)).toEqual(theirs);
  });
});

describe("a save without an answer, of a new record", () => {
  /** `create`: only that right goes, so what turns out to exist may still be changed. */
  type NewCause = "none" | "rule" | "role" | "create";
  const causes: NewCause[] = ["none", "rule", "role", "create"];

  function endOf(cause: NewCause, arrived: boolean, typed: string, heard: boolean): End {
    if (cause === "none") return "saved";
    // A rule for records says nothing about making one.
    if (!arrived) return cause === "rule" ? "saved" : "refused";
    if (typed === "nothing") return "saved";
    return cause === "create" && !heard ? "saved" : "later";
  }
  const cases = causes.flatMap((cause) =>
    (cause === "none" ? Object.keys(TYPINGS) : SOME)
      // One row has nowhere to go, and the calendar opens on whatever month it is.
      .filter((typed) => typed !== "a row moved" && typed !== "a date")
      .flatMap((typed) =>
        both.flatMap((arrived) =>
          // The form of a new record has nobody to hear of a rule from.
          (cause === "rule" || cause === "none" ? [false] : both).map((heard) => {
            const end = endOf(cause, arrived, typed, heard);
            const name = `${cause} lost, ${word(arrived, "arrived")}, ${word(heard, "heard")}, ${typed} typed: ${end}`;
            return { name, cause, arrived, typed, heard, end };
          }),
        ),
      ),
  );

  it.each(cases)("$name", async ({ cause, arrived, typed, heard, end }) => {
    open(null);
    await type(/^Customer name/, "Acme");
    await type(/^Phone/, "1");
    await addRow("Bolt", "5");
    await save(arrived ? "lost" : "unsent");
    const { type: typeMore, to } = TYPINGS[typed] ?? NOTHING;
    await typeMore();
    const typedContent = { ...NEW, ...to(NEW) };
    backend.noWrite = cause === "rule" || cause === "role" ? cause : null;
    backend.mayCreate = cause === "rule" || cause === "none";
    if (heard) {
      await act(() => queryClient.invalidateQueries({ queryKey: metaKeys.all }));
      await waitFor(async () => expect(await field(/^Phone/)).toHaveAttribute("readonly"));
    }
    await press("Try again");
    await expectMessage(end);

    const stored = { saved: worked(typedContent), later: NEW, refused: null }[end];
    expect(backend.rows.map(contentOf)).toEqual(stored === null ? [] : [stored]);
    if (end === "saved") {
      await waitFor(() => expect(screen.getByTestId("place")).toHaveTextContent("/rec-1"));
      return;
    }
    await expectForm({ ...typedContent, total: null });
    if (end === "later") {
      await press("Open the record");
      await waitFor(() => expect(screen.getByTestId("place")).toHaveTextContent("/rec-1"));
      return;
    }
    await press("Discard");
    await expectForm(EMPTY);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});

/** The right to read goes as well: the server tells that it was saved, and no more. */
describe("a save without an answer, of a record that can no longer be opened", () => {
  const OUT_OF_SIGHT = /you can no longer open this record. What you changed afterwards is not/;
  const REFUSED_NOW = /^Not saved: .* What you typed is still here, so you can copy it/;
  const NOT_THERE = /^Could not load this record\./;
  const WAYS = ["hidden", "closed"] as const;

  async function expectSaved(): Promise<void> {
    await waitFor(() => expect(useUiStore.getState().toasts).toHaveLength(1));
    expect(useUiStore.getState().toasts[0]).toMatchObject({
      title: "Saved, but you can no longer open this record.",
      stays: true,
    });
  }

  const cases = WAYS.flatMap((way) =>
    // The two only differ in the words of the refusal.
    (way === "hidden" ? SOME : ["nothing", "the same field"]).flatMap((typed) =>
      both.flatMap((arrived) =>
        both.map((heard) => {
          const end: End = !arrived ? "refused" : typed === "nothing" ? "saved" : "later";
          const name = `${way}, ${word(arrived, "arrived")}, ${word(heard, "heard")}, ${typed} typed: ${end}`;
          return { name, way, typed, arrived, heard, end };
        }),
      ),
    ),
  );

  it.each(cases)("a stored one, $name", async ({ way, typed, arrived, heard, end }) => {
    const row = await openAndChange("none");
    await save(arrived ? "lost" : "unsent");
    const { type: typeMore, to } = TYPINGS[typed] ?? NOTHING;
    await typeMore();
    backend.outOfSight = way;
    if (heard) {
      await loadAgain();
      expect(await screen.findByText(NOT_THERE)).toBeInTheDocument();
    }
    await press("Try again");
    if (end === "saved") {
      await expectSaved();
      expect(await screen.findByText(NOT_THERE)).toBeInTheDocument();
      await expectUnsaved(false);
      // It goes, unless the form had kept what was typed before anybody knew.
      if (!heard) expect(screen.queryByLabelText(/^Phone/)).not.toBeInTheDocument();
    } else {
      const message = end === "later" ? OUT_OF_SIGHT : REFUSED_NOW;
      expect(await screen.findByText(message)).toBeInTheDocument();
      expect(useUiStore.getState().toasts).toEqual([]);
      // Nobody can say what the server made of the total.
      await expectForm({ ...FIRST, ...to(FIRST), total: BEFORE.total });
      await expectUnsaved(true);
      // Again, and it is still the same answer: nothing is done twice.
      await press("Save");
      expect(await screen.findByText(message)).toBeInTheDocument();
    }
    expect(backend.rows.map(contentOf)).toEqual([arrived ? FIRST : BEFORE]);
    expect(row.version).toBe(arrived ? 3 : 1);
  });

  // Its answer was emptied, too: the server cannot tell any more what it was.
  const emptied = WAYS.flatMap((way) =>
    ["nothing", "the same field"].flatMap((typed) =>
      both.map((isNew) => ({ way, typed, isNew, record: isNew ? "a new" : "a stored" })),
    ),
  );
  it.each(emptied)("$record one, $way, anonymized, $typed typed", async ({ way, typed, isNew }) => {
    if (isNew) {
      open(null);
      await type(/^Customer name/, "Acme");
      await type(/^Phone/, "1");
      await addRow("Bolt", "5");
    } else await openAndChange("none");
    await save("lost");
    const { type: typeMore, to } = TYPINGS[typed] ?? NOTHING;
    await typeMore();
    backend.anonymize();
    backend.outOfSight = way;
    await press("Try again");
    if (typed === "nothing") await expectSaved();
    else {
      expect(await screen.findByText(OUT_OF_SIGHT)).toBeInTheDocument();
      expect(useUiStore.getState().toasts).toEqual([]);
      const sent = isNew ? NEW : FIRST;
      await expectForm({ ...sent, ...to(sent), total: isNew ? null : BEFORE.total });
      await expectUnsaved(true);
    }
    expect(backend.rows).toHaveLength(1);
    expect(backend.rows[0]).toMatchObject({ phone: null });
  });

  const newCases = WAYS.flatMap((way) => SOME.map((typed) => ({ way, typed })));
  it.each(newCases)("a new one, $way, arrived, $typed typed", async ({ way, typed }) => {
    open(null);
    await type(/^Customer name/, "Acme");
    await type(/^Phone/, "1");
    await addRow("Bolt", "5");
    await save("lost");
    const { type: typeMore, to } = TYPINGS[typed] ?? NOTHING;
    await typeMore();
    backend.outOfSight = way;
    await press("Try again");
    if (typed === "nothing") {
      await expectSaved();
      await expectForm(EMPTY);
    } else {
      expect(await screen.findByText(OUT_OF_SIGHT)).toBeInTheDocument();
      await expectForm({ ...NEW, ...to(NEW), total: null });
      expect(screen.queryByRole("button", { name: "Open the record" })).not.toBeInTheDocument();
      await press("Save");
      expect(await screen.findByText(OUT_OF_SIGHT)).toBeInTheDocument();
    }
    expect(backend.rows.map(contentOf)).toEqual([NEW]);
  });

  it.each(WAYS)("an action, too (%s)", async (way) => {
    const row = openStored();
    backend.fates = ["lost"];
    await press("Submit");
    await press("Submit");
    await screen.findByText(UNANSWERED);
    backend.outOfSight = way;
    await press("Try again");
    await waitFor(() => expect(useUiStore.getState().toasts).toHaveLength(1));
    expect(useUiStore.getState().toasts[0]?.title).toMatch(
      /^This went through the first time .* you can no longer open the record\.$/,
    );
    expect(await screen.findByText("Could not load this record.")).toBeInTheDocument();
    expect(row.docstatus).toBe(1);
  });
});

/**
 * The first save is stored, and an anonymization has emptied its answer (#550):
 * the server says that it was saved, and no longer what. The erased value may
 * still stand in the form, so nothing goes on top of that save until the person
 * has loaded the record anew (#584).
 */
describe("a save whose answer is no longer kept", () => {
  const erased = (content: Content): Content => ({ ...content, phone: "" });
  const CREATED = /had already created the record/;

  /** Every button that would save is pressed once more: nothing is sent, or stored. */
  async function pressAgain(expectSame: () => Promise<unknown>): Promise<void> {
    const { writes } = backend;
    const stored = backend.rows.map(contentOf);
    for (const name of ["Save", "Try again", "Save"]) {
      const button = screen.queryByRole("button", { name });
      if (button === null || button.matches(":disabled")) continue;
      await user.click(button);
      await expectSame();
    }
    expect(backend.rows.map(contentOf)).toEqual(stored);
    expect(backend.writes).toBe(writes);
  }
  const expectConflict = async () => expect(await screen.findByText(CONFLICT)).toBeInTheDocument();

  const cases = CAUSES.flatMap((cause) =>
    SOME.flatMap((typed) =>
      both.flatMap((heard) => {
        const buttons: Button[] = cause === "none" ? ["Save", "Try again"] : ["Try again"];
        // A form that has not heard of the lost right would send it on top.
        const kept = cause === "none" || !heard ? "conflict" : "later";
        const end: End | "conflict" = typed === "nothing" ? "saved" : kept;
        return buttons.map((button) => {
          const name = `${cause} lost, ${word(heard, "heard")}, ${typed} typed, ${button}: ${end}`;
          return { name, cause, typed, heard, button, end };
        });
      }),
    ),
  );

  it.each(cases)("a stored record, $name", async ({ cause, typed, heard, button, end }) => {
    const row = await openAndChange(cause);
    await save("lost");
    const { type: typeMore, to } = TYPINGS[typed] ?? NOTHING;
    await typeMore();
    backend.anonymize();
    await takeAway(cause, heard);
    await press(button);
    const stored = erased(FIRST);
    if (end === "conflict") {
      const typedContent = { ...FIRST, ...to(FIRST), total: BEFORE.total };
      await expectConflict();
      await expectForm(typedContent);
      await pressAgain(expectConflict);
      await expectForm(typedContent);
      expect(useUiStore.getState().toasts).toEqual([]);
      expect(contentOf(row)).toEqual(stored);
      await press("Reload");
    } else {
      await expectMessage(end);
      // What was sent and is erased goes from the form; what was typed since stays.
      await expectForm({ ...stored, ...to(FIRST) });
      await expectUnsaved(end !== "saved");
      if (end === "later") {
        expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
        await press("Discard");
      }
    }
    await expectForm(stored);
    expect(backend.rows.map(contentOf)).toEqual([stored]);
    expect(row.version).toBe(4);
  });

  // The erased record looks as it did before the first save: no comparison and
  // no version tells that what is in the form was erased.
  const BLANK = erased(BEFORE);
  const FILLED = { ...BLANK, phone: "1" };
  const loads = ["never", "before", "after", "before and after"] as const;
  const blankCases = SOME.flatMap((typed) =>
    loads.flatMap((loaded) =>
      (["Save", "Try again"] as const).flatMap((button) =>
        (["Reload", "Discard"] as const).map((way) => {
          const end = typed === "nothing" ? "saved" : "conflict";
          const name = `${typed} typed, loaded again ${loaded}, ${button}: ${end}, ${way}`;
          return { name, typed, loaded, button, way, end };
        }),
      ),
    ),
  );
  it.each(blankCases)("an empty field, $name", async ({ typed, loaded, button, way, end }) => {
    const row = openRecord("none", BLANK);
    await type(/^Phone/, "1");
    await save("lost");
    const { type: typeMore, to } = TYPINGS[typed] ?? NOTHING;
    await typeMore();
    backend.anonymize();
    if (loaded.startsWith("before")) await loadAgain();
    await press(button);
    if (end === "saved") await expectMessage(end);
    else await expectConflict();
    if (loaded.endsWith("after")) await loadAgain();
    if (end === "conflict") {
      const typedContent = { ...FILLED, ...to(FILLED) };
      await expectConflict();
      await expectForm(typedContent);
      await pressAgain(expectConflict);
      await expectForm(typedContent);
      await press(way);
      if (way === "Discard") await loadAgain();
    }
    await expectForm(BLANK);
    expect(contentOf(row)).toEqual(BLANK);
    expect(row.version).toBe(4);

    // The record is loaded anew: what is typed now is new, and is saved.
    useUiStore.getState().clearToasts();
    await type(/^Discount/, "7");
    await press("Save");
    await expectMessage("saved");
    expect(contentOf(row)).toEqual({ ...BLANK, discount: 7 });
  });

  it("an empty field, loaded with the first save and again after it was erased", async () => {
    const row = openRecord("none", BLANK);
    await type(/^Phone/, "1");
    await save("lost");
    await PHONE.type();
    await loadAgain();
    backend.anonymize();
    await press("Try again");
    await expectConflict();
    // It looks as at the start again, which does not take the message away.
    await loadAgain();
    await expectConflict();
    await pressAgain(expectConflict);
    expect(contentOf(row)).toEqual(BLANK);
  });

  it.each(both)("an empty field, two saves, loaded again in between: %s", async (loaded) => {
    const row = openRecord("none", BLANK);
    await type(/^Phone/, "1");
    await save("lost");
    await type(/^Discount/, "2.5");
    backend.fates = ["unsent"];
    await press("Save");
    await screen.findByText(UNANSWERED);
    backend.anonymize();
    if (loaded) await loadAgain();
    await press("Try again");
    await expectConflict();
    await loadAgain();
    await pressAgain(expectConflict);
    expect(contentOf(row)).toEqual(BLANK);
    await press("Reload");
    await expectForm(BLANK);
  });

  // Only one of the fields that were sent is closed by then: the others can be saved.
  it.each(SOME.filter((typed) => typed !== "a number"))(
    "one field closed, a stored record, %s typed",
    async (typed) => {
      const row = await openAndChange("none");
      await save("lost");
      const { type: typeMore, to } = TYPINGS[typed] ?? NOTHING;
      await typeMore();
      backend.anonymize();
      await closeDiscount();
      await press("Try again");
      const stored = erased(FIRST);
      if (typed === "nothing") await expectMessage("saved");
      else {
        await expectMessage("later");
        await expectForm({ ...stored, ...to(FIRST) });
        await pressAgain(expectConflict);
        await expectForm({ ...stored, ...to(FIRST) });
        await press("Reload");
      }
      await expectForm(stored);
      expect(contentOf(row)).toEqual(stored);
      expect(row.version).toBe(4);
    },
  );

  it.each(SOME.filter((typed) => typed !== "a number"))(
    "one field closed, a new record, %s typed",
    async (typed) => {
      open(null);
      await type(/^Customer name/, "Acme");
      await type(/^Phone/, "1");
      await type(/^Discount/, "3");
      await addRow("Bolt", "5");
      await save("lost");
      const { type: typeMore, to } = TYPINGS[typed] ?? NOTHING;
      await typeMore();
      backend.anonymize();
      await closeDiscount();
      await press("Try again");
      const sent = { ...NEW, discount: 3 };
      if (typed === "nothing") await expectMessage("saved");
      else {
        await expectMessage("later");
        await pressAgain(async () => expect(await screen.findByText(CREATED)).toBeInTheDocument());
        await expectForm({ ...sent, ...to(sent), total: null });
        await press("Open the record");
      }
      await waitFor(() => expect(screen.getByTestId("place")).toHaveTextContent("/rec-1"));
      expect(backend.rows.map(contentOf)).toEqual([erased(sent)]);
    },
  );

  async function closeDiscount(): Promise<void> {
    backend.readOnlyFields = ["discount"];
    await act(() => queryClient.invalidateQueries({ queryKey: metaKeys.all }));
    await loadAgain();
    await waitFor(async () => expect(await field(/^Discount/)).toHaveAttribute("readonly"));
  }

  it.each(CAUSES)("two of them, %s lost: nobody can tell which one it was", async (cause) => {
    const row = await openAndChange(cause);
    await save("lost");
    await ROW.type();
    backend.fates = ["unsent"];
    const writes = backend.writes + 1;
    await press("Save");
    await waitFor(() => expect(backend.writes).toBe(writes));
    await screen.findByText(UNANSWERED);
    backend.anonymize();
    await takeAway(cause, false);
    await press("Try again");
    await expectConflict();
    await pressAgain(expectConflict);
    await expectForm({ ...FIRST, ...ROW.to(FIRST), total: BEFORE.total });
    expect(contentOf(row)).toEqual(erased(FIRST));
    await press("Reload");
    await expectForm(erased(FIRST));
  });

  const newCases = (["none", "rule", "role", "create"] as const).flatMap((cause) =>
    SOME.flatMap((typed) =>
      // The form of a new record has nobody to hear of a rule from.
      (cause === "rule" || cause === "none" ? [false] : both).map((heard) => {
        const kept = heard ? "later" : "to be opened";
        const end = typed === "nothing" ? "saved" : kept;
        const name = `${cause} lost, ${word(heard, "heard")}, ${typed} typed: ${end}`;
        return { name, cause, typed, heard, end };
      }),
    ),
  );

  it.each(newCases)("a new record, $name", async ({ cause, typed, heard, end }) => {
    open(null);
    await type(/^Customer name/, "Acme");
    await type(/^Phone/, "1");
    await addRow("Bolt", "5");
    await save("lost");
    const { type: typeMore, to } = TYPINGS[typed] ?? NOTHING;
    await typeMore();
    backend.anonymize();
    backend.noWrite = cause === "rule" || cause === "role" ? cause : null;
    backend.mayCreate = cause === "rule" || cause === "none";
    if (heard) {
      await act(() => queryClient.invalidateQueries({ queryKey: metaKeys.all }));
      await waitFor(async () => expect(await field(/^Phone/)).toHaveAttribute("readonly"));
    }
    await press("Try again");
    if (end === "saved") await expectMessage(end);
    else {
      const message = end === "later" ? LATER : CREATED;
      expect(await screen.findByText(message)).toBeInTheDocument();
      await expectForm({ ...NEW, ...to(NEW), total: null });
      if (!heard) {
        // Once more, and it still makes no second one.
        await press("Save");
        expect(await screen.findByText(message)).toBeInTheDocument();
      }
      await press("Open the record");
    }
    await waitFor(() => expect(screen.getByTestId("place")).toHaveTextContent("/rec-1"));
    expect(backend.rows.map(contentOf)).toEqual([erased(NEW)]);
  });
});
