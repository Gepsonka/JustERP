import { describe, expect, it } from "vitest";
import { ApiError } from "../src/api-client.js";
import {
  isAnswerMissing,
  isOutcomeUnknown,
  RepeatSafeUpdate,
  RepeatSafeWrite,
  StillUnanswered,
  WentThroughOutOfSight,
} from "../src/repeat-safe.js";

const LOST = new TypeError("Failed to fetch");
const REFUSED = new ApiError(400, "invalid");
const TROUBLE = new ApiError(500, "trouble");

/**
 * The API's rules for keys. `fate` says what happens to each attempt: an
 * error that is thrown before anything is stored, or "lost": stored, but the
 * answer does not arrive.
 */
function server(...fate: (Error | "lost" | "fine")[]) {
  const records: string[] = [];
  const keys: string[] = [];
  const stored = new Map<string, { content: string; record: number }>();
  const send = (content: string, key: string): Promise<number> => {
    const next = fate.shift() ?? "fine";
    keys.push(key);
    if (next instanceof Error) return Promise.reject(next);
    const before = stored.get(key);
    if (before !== undefined && before.content !== content) {
      const fieldErrors = [{ field: "Idempotency-Key", message: "used" }];
      return Promise.reject(new ApiError(422, "used", { fieldErrors }));
    }
    const record = before?.record ?? records.push(content);
    stored.set(key, { content, record });
    return next === "lost" ? Promise.reject(LOST) : Promise.resolve(record);
  };
  return { records, keys, write: new RepeatSafeWrite(send) };
}

describe("RepeatSafeWrite", () => {
  it("does the same thing once, however often its answer is lost", async () => {
    const { records, write } = server("lost", "lost");
    await expect(write.run("a")).rejects.toBe(LOST);
    await expect(write.run("a")).rejects.toBe(LOST);
    expect(await write.run("a")).toEqual({ answer: 1, earlier: null });
    expect(records).toEqual(["a"]);
  });

  it("finds the first record when the content was changed after a lost answer", async () => {
    const { records, write } = server("lost");
    await expect(write.run("a")).rejects.toBe(LOST);
    expect(await write.run("b")).toEqual({ answer: 1, earlier: "a" });
    expect(records).toEqual(["a"]);
  });

  it("creates only the changed content when the first one never arrived", async () => {
    const { records, write } = server(LOST, TROUBLE);
    await expect(write.run("a")).rejects.toBe(LOST);
    await expect(write.run("b")).rejects.toMatchObject({ cause: TROUBLE });
    expect(await write.run("c")).toEqual({ answer: 1, earlier: null });
    expect(records).toEqual(["c"]);
  });

  it("knows which of several unanswered attempts it was", async () => {
    const { records, write } = server(LOST, "lost", LOST);
    for (const content of ["a", "b", "c"]) await expect(write.run(content)).rejects.toBe(LOST);
    expect(await write.run("d")).toEqual({ answer: 1, earlier: "b" });
    expect(records).toEqual(["b"]);
  });

  it("goes on looking when the answer is lost once more", async () => {
    const { records, write } = server("lost", "fine", LOST);
    await expect(write.run("a")).rejects.toBe(LOST);
    await expect(write.run("b")).rejects.toBe(LOST);
    expect(await write.run("b")).toEqual({ answer: 1, earlier: "a" });
    expect(records).toEqual(["a"]);
  });

  it("starts anew after an answer, and when it is told to", async () => {
    const { records, keys, write } = server("fine", "lost");
    await write.run("a");
    await expect(write.run("a")).rejects.toBe(LOST);
    write.forget();
    await write.run("a");
    expect(records).toEqual(["a", "a", "a"]);
    expect(new Set(keys).size).toBe(3);
  });

  it("keeps the key after a refusal, which used nothing up", async () => {
    const { keys, write } = server(REFUSED);
    await expect(write.run("a")).rejects.toBe(REFUSED);
    await write.run("b");
    expect(new Set(keys).size).toBe(1);
  });
});

describe("settling what is open, without sending anything new", () => {
  it("finds what went through, whichever attempt it was", async () => {
    const { records, write } = server("lost", LOST);
    for (const content of ["a", "b"]) await expect(write.run(content)).rejects.toBe(LOST);
    expect(write.waiting).toBe("b");
    expect(await write.settle()).toEqual({ answer: 1, sent: "a" });
    expect(records).toEqual(["a"]);
    expect(write.waiting).toBeNull();
  });

  it("makes the last attempt when none had gone through", async () => {
    const { records, write } = server(LOST, LOST);
    for (const content of ["a", "b"]) await expect(write.run(content)).rejects.toBe(LOST);
    expect(await write.settle()).toEqual({ answer: 1, sent: "b" });
    expect(records).toEqual(["b"]);
  });

  it("says so when the API refuses it now, and stays open without an answer", async () => {
    const refused = new ApiError(403, "forbidden");
    const { records, write } = server(LOST, LOST, refused);
    await expect(write.run("a")).rejects.toBe(LOST);
    await expect(write.settle()).rejects.toBe(LOST);
    expect(write.isOpen).toBe(true);
    await expect(write.settle()).rejects.toBe(refused);
    expect(write.isOpen).toBe(false);
    expect(records).toEqual([]);
  });

  it("sends nothing when nothing is open", async () => {
    const { keys, write } = server();
    await expect(write.settle()).rejects.toThrow("Nothing was sent");
    expect(keys).toEqual([]);
  });
});

describe("a question that is open", () => {
  const UNAVAILABLE = new ApiError(503, "x");

  it("stays open through answers that say nothing about the first attempt", async () => {
    const collided = new ApiError(409, "x", { details: { retryable: true } });
    const expired = new ApiError(401, "x");
    const hurried = new ApiError(429, "x");
    const fates = [TROUBLE, UNAVAILABLE, collided, expired, hurried];
    const { records, write } = server("lost", ...fates);
    await expect(write.run("a")).rejects.toBe(LOST);
    for (const cause of fates) {
      const caught = await write.run("a").catch((error: unknown) => error);
      expect(caught).toBeInstanceOf(StillUnanswered);
      expect(caught).toMatchObject({ cause });
      expect(isAnswerMissing(caught)).toBe(true);
      expect(write.isOpen).toBe(true);
    }
    expect(await write.run("a")).toEqual({ answer: 1, earlier: null });
    expect(write.isOpen).toBe(false);
    expect(records).toEqual(["a"]);
  });

  it("is closed by a refusal, and never opened by the API's own error", async () => {
    const { write } = server(UNAVAILABLE, LOST, REFUSED, UNAVAILABLE);
    await expect(write.run("a")).rejects.toBe(UNAVAILABLE);
    expect(write.isOpen).toBe(false);
    await expect(write.run("a")).rejects.toBe(LOST);
    await expect(write.run("a")).rejects.toBe(REFUSED);
    expect(write.isOpen).toBe(false);
    await expect(write.run("a")).rejects.toBe(UNAVAILABLE);
  });

  it("stays open when asking for the earlier attempt fails", async () => {
    // The changed content is refused for its key, then the server is in trouble.
    const { write } = server("lost", "fine", UNAVAILABLE);
    await expect(write.run("a")).rejects.toBe(LOST);
    await expect(write.run("b")).rejects.toBeInstanceOf(StillUnanswered);
    expect(await write.run("b")).toEqual({ answer: 1, earlier: "a" });
  });
});

describe("a write that went through, with its record out of sight", () => {
  const refusal = () => new ApiError(404, "gone", { details: { went_through: true } });
  const used = () =>
    new ApiError(422, "used", { fieldErrors: [{ field: "Idempotency-Key", message: "used" }] });

  it("says what went through, and stays the same write", async () => {
    const keys = new Set<string>();
    const write = new RepeatSafeWrite((content: string, key: string): Promise<number> => {
      const isFirst = keys.size === 0;
      keys.add(key);
      return Promise.reject(isFirst ? LOST : content === "a" ? refusal() : used());
    });
    await expect(write.run("a")).rejects.toBe(LOST);
    for (const content of ["a", "b", "b"]) {
      const caught: unknown = await write.run(content).catch((error: unknown) => error);
      expect(caught).toBeInstanceOf(WentThroughOutOfSight);
      expect(caught).toMatchObject({ status: 404, sent: "a" });
    }
    expect(keys.size).toBe(1);
  });

  it("names the content of a change, without its version", async () => {
    let calls = 0;
    const update = new RepeatSafeUpdate<string, { version: number }>(() =>
      Promise.reject((calls += 1) === 1 ? LOST : refusal()),
    );
    await expect(update.run("a", 1)).rejects.toBe(LOST);
    await expect(update.settle()).rejects.toMatchObject({ sent: "a" });
    await expect(update.run("a", 1)).rejects.toMatchObject({ sent: "a" });
  });
});

describe("RepeatSafeUpdate", () => {
  const CONFLICT = new ApiError(409, "changed");

  /** One record with its version, the API's rules for keys, and what happens to each change. */
  function record(...fate: (Error | "lost" | "fine")[]) {
    const stored = { version: 1, content: "" };
    const answers = new Map<string, { sent: string; answer: typeof stored }>();
    const change = (content: string): void => {
      // Totals over rows move the version once more.
      Object.assign(stored, { version: stored.version + 2, content });
    };
    const update = new RepeatSafeUpdate<string, typeof stored>((content, version, key) => {
      const next = fate.shift() ?? "fine";
      if (next instanceof Error) return Promise.reject(next);
      const sent = JSON.stringify([content, version]);
      const before = answers.get(key);
      if (before !== undefined && before.sent !== sent) {
        const fieldErrors = [{ field: "Idempotency-Key", message: "used" }];
        return Promise.reject(new ApiError(422, "used", { fieldErrors }));
      }
      if (before === undefined) {
        if (version !== stored.version) return Promise.reject(CONFLICT);
        change(content);
        answers.set(key, { sent, answer: { ...stored } });
      }
      return next === "lost" ? Promise.reject(LOST) : Promise.resolve(answers.get(key)!.answer);
    });
    return { stored, update, other: () => change("theirs") };
  }

  it("goes on from its own change, also when several answers in a row get lost", async () => {
    // The form knows only version 1 all the time.
    const { stored, update } = record("lost", "fine", "fine", "lost");
    await expect(update.run("a", 1)).rejects.toBe(LOST);
    expect(stored.content).toBe("a");
    // "a" is found, and the answer to "b" gets lost on top of it.
    await expect(update.run("b", 1)).rejects.toBe(LOST);
    expect(stored.content).toBe("b");
    expect(await update.run("c", 1)).toEqual({ version: 7, content: "c" });
  });

  it("tells of the earlier change before the next one is refused", async () => {
    const REFUSAL = new ApiError(403, "no right any more");
    const { stored, update } = record("lost", "fine", "fine", REFUSAL);
    await expect(update.run("a", 1)).rejects.toBe(LOST);
    const found: unknown[] = [];
    const run = update.run("b", 1, (answer, sent) => {
      found.push([answer, sent]);
      return "rest of b";
    });
    await expect(run).rejects.toBe(REFUSAL);
    expect(found).toEqual([[{ version: 3, content: "a" }, "a"]]);
    expect(await update.run("rest of b", 1)).toEqual({ version: 5, content: "rest of b" });
    expect(stored.version).toBe(5);
  });

  it("sends nothing more when the earlier change was all of it", async () => {
    const { stored, update } = record("lost");
    await expect(update.run("a", 1)).rejects.toBe(LOST);
    expect(await update.run("a again", 1, () => null)).toEqual({ version: 3, content: "a" });
    expect(stored).toEqual({ version: 3, content: "a" });
  });

  it("goes on from its own change when the next one never arrived", async () => {
    const { update } = record("lost", "fine", "fine", LOST);
    await expect(update.run("a", 1)).rejects.toBe(LOST);
    await expect(update.run("b", 1)).rejects.toBe(LOST);
    expect(await update.run("c", 1)).toEqual({ version: 5, content: "c" });
  });

  it("gets the first answer for the same change, whatever happened since", async () => {
    const { stored, update, other } = record("lost");
    await expect(update.run("a", 1)).rejects.toBe(LOST);
    expect(update.isOpen).toBe(true);
    other();
    expect(await update.run("a", 1)).toEqual({ version: 3, content: "a" });
    expect(update.isOpen).toBe(false);
    expect(stored.content).toBe("theirs");
  });

  it("settles with what was sent, and goes on from the version that made", async () => {
    const { update } = record("lost");
    await expect(update.run("a", 1)).rejects.toBe(LOST);
    expect(update.waiting).toBe("a");
    expect(await update.settle()).toEqual({ stored: { version: 3, content: "a" }, sent: "a" });
    expect(update.waiting).toBeNull();
    expect(await update.run("b", 1)).toEqual({ version: 5, content: "b" });
  });

  it("does not take somebody else's change for its own", async () => {
    const { stored, update, other } = record(LOST);
    await expect(update.run("a", 1)).rejects.toBe(LOST);
    other();
    await expect(update.run("a", 1)).rejects.toBe(CONFLICT);
    expect(update.isOpen).toBe(false);
    expect(stored.content).toBe("theirs");
  });

  it("nor one that followed its own", async () => {
    const { stored, update, other } = record("lost");
    await expect(update.run("a", 1)).rejects.toBe(LOST);
    other();
    await expect(update.run("b", 1)).rejects.toBe(CONFLICT);
    expect(stored.content).toBe("theirs");
  });

  it("goes on from what the caller has seen since, if that is newer", async () => {
    const { update, other } = record("lost");
    await expect(update.run("a", 1)).rejects.toBe(LOST);
    other();
    expect(await update.run("b", 5)).toEqual({ version: 7, content: "b" });
  });

  it("nor a second change of the same user when every answer arrived", async () => {
    const { stored, update } = record();
    await update.run("a", 1);
    await expect(update.run("from an old tab", 1)).rejects.toBe(CONFLICT);
    expect(stored.content).toBe("a");
  });
});

describe("what an error says about the write", () => {
  const LOST_AT_GATEWAY = new ApiError(504, "x");
  const BROKEN = new SyntaxError("half an answer");

  it("tells a clear answer from none", () => {
    for (const caught of [LOST, TROUBLE, LOST_AT_GATEWAY, BROKEN]) {
      expect(isOutcomeUnknown(caught)).toBe(true);
    }
    for (const caught of [REFUSED, new ApiError(409, "x"), new ApiError(401, "x")]) {
      expect(isOutcomeUnknown(caught)).toBe(false);
    }
  });

  it("believes the API that its own error undid everything", () => {
    expect([LOST, LOST_AT_GATEWAY, BROKEN].map(isAnswerMissing)).toEqual([true, true, true]);
    expect([TROUBLE, new ApiError(503, "x"), REFUSED].map(isAnswerMissing)).toEqual([
      false,
      false,
      false,
    ]);
  });
});
