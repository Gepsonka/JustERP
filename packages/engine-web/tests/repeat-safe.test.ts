import { describe, expect, it } from "vitest";
import { ApiError } from "../src/api-client.js";
import {
  isAnswerGone,
  isAnswerMissing,
  isOutcomeUnknown,
  isVersionConflict,
  recordOf,
  RepeatSafeUpdate,
  RepeatSafeWrite,
  StillUnanswered,
} from "../src/repeat-safe.js";
import type { RecordRef } from "../src/types.js";

const LOST = new TypeError("Failed to fetch");
const REFUSED = new ApiError(400, "invalid");
const TROUBLE = new ApiError(500, "trouble");

/** The API's answer to a repeated write whose first answer it no longer keeps. */
function gone(id: string): ApiError {
  return new ApiError(410, "gone", { details: { records: [{ entity: "test.Order", id }] } });
}

/**
 * The API's rules for keys. `fate` says what happens to each attempt: an
 * error that is thrown before anything is stored, or "lost": stored, but the
 * answer does not arrive.
 */
function server(...fate: (Error | "lost" | "fine")[]) {
  const records: string[] = [];
  const keys: string[] = [];
  const stored = new Map<string, { content: string; record: number }>();
  let anonymized = false;
  const send = (content: string, key: string): Promise<number> => {
    const next = fate.shift() ?? "fine";
    keys.push(key);
    if (next instanceof Error) return Promise.reject(next);
    const before = stored.get(key);
    if (before !== undefined && anonymized) return Promise.reject(gone("rec-1"));
    if (before !== undefined && before.content !== content) {
      const fieldErrors = [{ field: "Idempotency-Key", message: "used" }];
      return Promise.reject(new ApiError(422, "used", { fieldErrors }));
    }
    const record = before?.record ?? records.push(content);
    stored.set(key, { content, record });
    return next === "lost" ? Promise.reject(LOST) : Promise.resolve(record);
  };
  /** Reads fail as writes do; a record is read as 100 plus its number. */
  const read = ({ id }: RecordRef): Promise<number> => {
    const next = fate.shift() ?? "fine";
    if (next instanceof Error) return Promise.reject(next);
    return Promise.resolve(100 + Number(id.slice(4)));
  };
  const write = new RepeatSafeWrite(send, read);
  return { records, keys, write, anonymize: () => (anonymized = true) };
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

describe("an answer that is no longer kept", () => {
  it("is replaced by the record as it is now", async () => {
    const { records, keys, write, anonymize } = server("lost");
    await expect(write.run("a")).rejects.toBe(LOST);
    anonymize();
    expect(await write.run("a")).toEqual({ answer: 101, earlier: null });
    expect(records).toEqual(["a"]);
    // That was it: what comes next is another record.
    await write.run("b");
    expect(records).toEqual(["a", "b"]);
    expect(new Set(keys).size).toBe(2);
  });

  it("is asked for again when the record could not be read", async () => {
    const { records, write, anonymize } = server("lost", "fine", LOST);
    await expect(write.run("a")).rejects.toBe(LOST);
    anonymize();
    await expect(write.run("a")).rejects.toBe(LOST);
    expect(write.isOpen).toBe(true);
    expect(await write.run("a")).toEqual({ answer: 101, earlier: null });
    expect(records).toEqual(["a"]);
  });

  it("does not stand for other content, and never makes a second record", async () => {
    const { records, write, anonymize } = server("lost");
    await expect(write.run("a")).rejects.toBe(LOST);
    anonymize();
    for (let attempt = 0; attempt < 2; attempt += 1) {
      const caught = await write.run("b").catch((error: unknown) => error);
      expect(isAnswerGone(caught) && recordOf(caught)).toEqual({
        entity: "test.Order",
        id: "rec-1",
      });
      expect(isAnswerMissing(caught)).toBe(false);
    }
    expect(write.isOpen).toBe(false);
    expect(records).toEqual(["a"]);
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

  it("gets a clear answer in a suspended company, and is still answered after it", async () => {
    const suspended = new ApiError(403, "x", { type: "tenant_suspended" });
    const { records, write } = server("lost", suspended, "fine", suspended);
    await expect(write.run("a")).rejects.toBe(LOST);
    const caught = await write.run("a").catch((error: unknown) => error);
    expect(caught).toBe(suspended);
    expect(isAnswerMissing(caught)).toBe(false);
    // Nobody looked at the key: the first attempt may have gone through.
    expect(write.isOpen).toBe(true);
    await expect(write.run("b")).rejects.toBe(suspended);
    expect(write.isOpen).toBe(true);
    expect(await write.run("b")).toEqual({ answer: 1, earlier: "a" });
    expect(records).toEqual(["a"]);
  });

  it("is not opened by a suspension alone: nothing was done", async () => {
    const suspended = new ApiError(403, "x", { type: "tenant_suspended" });
    const { write } = server(suspended);
    await expect(write.run("a")).rejects.toBe(suspended);
    expect(write.isOpen).toBe(false);
  });

  it("stays open when asking for the earlier attempt fails", async () => {
    // The changed content is refused for its key, then the server is in trouble.
    const { write } = server("lost", "fine", UNAVAILABLE);
    await expect(write.run("a")).rejects.toBe(LOST);
    await expect(write.run("b")).rejects.toBeInstanceOf(StillUnanswered);
    expect(await write.run("b")).toEqual({ answer: 1, earlier: "a" });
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
    let anonymized = false;
    const send = (content: string, version: number, key: string): Promise<typeof stored> => {
      const next = fate.shift() ?? "fine";
      if (next instanceof Error) return Promise.reject(next);
      const sent = JSON.stringify([content, version]);
      const before = answers.get(key);
      if (before !== undefined && anonymized) return Promise.reject(gone("rec-1"));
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
    };
    const update = new RepeatSafeUpdate(send, () => Promise.resolve({ ...stored }));
    const anonymize = (): void => {
      anonymized = true;
      change("erased");
    };
    return { stored, update, other: () => change("theirs"), anonymize };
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

  it("shows the record as it is once its answer is no longer kept", async () => {
    const { update, anonymize } = record("lost");
    await expect(update.run("a", 1)).rejects.toBe(LOST);
    anonymize();
    expect(await update.run("a", 1)).toEqual({ version: 5, content: "erased" });
  });

  it("never puts other content on top of a record that was anonymized", async () => {
    const { stored, update, anonymize } = record("lost");
    await expect(update.run("a", 1)).rejects.toBe(LOST);
    anonymize();
    const caught = await update.run("a and more", 1).catch((error: unknown) => error);
    expect(isVersionConflict(caught)).toBe(true);
    await expect(update.run("a and more", 1)).rejects.toBe(CONFLICT);
    expect(stored.content).toBe("erased");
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
