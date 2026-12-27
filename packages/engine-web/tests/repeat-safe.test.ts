import { describe, expect, it } from "vitest";
import { ApiError } from "../src/api-client.js";
import { isOutcomeUnknown, RepeatSafeWrite } from "../src/repeat-safe.js";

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

describe("isOutcomeUnknown", () => {
  it("tells a clear answer from none", () => {
    expect([LOST, TROUBLE, new DOMException("x", "AbortError")].map(isOutcomeUnknown)).toEqual([
      true,
      true,
      true,
    ]);
    expect([REFUSED, new ApiError(409, "x"), new Error("bug"), null].map(isOutcomeUnknown)).toEqual(
      [false, false, false, false],
    );
  });
});
