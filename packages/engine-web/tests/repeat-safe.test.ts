import { describe, expect, it } from "vitest";
import { ApiError } from "../src/api-client.js";
import {
  isAnswerMissing,
  isOutcomeUnknown,
  RepeatSafeUpdate,
  RepeatSafeWrite,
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
    await expect(write.run("b")).rejects.toBe(TROUBLE);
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

describe("RepeatSafeUpdate", () => {
  const CONFLICT = new ApiError(409, "changed");

  /** One record with its version, and what happens to each change. */
  function record(...fate: (Error | "lost" | "fine")[]) {
    const stored = { version: 1, modified_by: "me", content: "" };
    const update = new RepeatSafeUpdate<string, typeof stored>(
      (content, version) => {
        const next = fate.shift() ?? "fine";
        if (next instanceof Error) return Promise.reject(next);
        if (version !== stored.version) return Promise.reject(CONFLICT);
        Object.assign(stored, { version: version + 1, modified_by: "me", content });
        return next === "lost" ? Promise.reject(LOST) : Promise.resolve({ ...stored });
      },
      () => Promise.resolve({ ...stored }),
      "me",
    );
    const other = (): void => {
      Object.assign(stored, {
        version: stored.version + 1,
        modified_by: "somebody else",
        content: "theirs",
      });
    };
    return { stored, update, other };
  }

  it("goes on from its own change, also when several answers in a row get lost", async () => {
    // The form knows only version 1 all the time.
    const { stored, update } = record("lost", "fine", "lost");
    await expect(update.run("a", 1)).rejects.toBe(LOST);
    expect(update.isOwn(stored)).toBe(true);
    await expect(update.run("b", 1)).rejects.toBe(LOST);
    expect(await update.run("c", 1)).toMatchObject({ version: 4, content: "c" });
  });

  it("goes on from its own change when the next one never arrived", async () => {
    const { update } = record("lost", CONFLICT, LOST);
    await expect(update.run("a", 1)).rejects.toBe(LOST);
    await expect(update.run("b", 1)).rejects.toBe(LOST);
    expect(await update.run("c", 1)).toMatchObject({ version: 3, content: "c" });
  });

  it("keeps the content that was sent last", async () => {
    const { stored, update } = record("lost");
    await expect(update.run("a", 1)).rejects.toBe(LOST);
    expect(await update.run("b", 1)).toMatchObject({ version: 3, content: "b" });
    expect(stored.content).toBe("b");
  });

  it("does not take somebody else's change for its own", async () => {
    const { stored, update, other } = record(LOST);
    await expect(update.run("a", 1)).rejects.toBe(LOST);
    other();
    await expect(update.run("a", 1)).rejects.toBe(CONFLICT);
    expect(stored.content).toBe("theirs");
  });

  it("nor one that followed its own", async () => {
    const { stored, update, other } = record("lost");
    await expect(update.run("a", 1)).rejects.toBe(LOST);
    other();
    await expect(update.run("b", 1)).rejects.toBe(CONFLICT);
    expect(stored.content).toBe("theirs");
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
