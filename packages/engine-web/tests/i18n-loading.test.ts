/**
 * How the files of a language load (#614): all at once, and one that fails
 * leaves the others.
 */
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  loadMessages,
  registerKernelCatalogs,
  registerModuleCatalogs,
  resetModuleCatalogs,
  type Catalog,
  type CatalogLoader,
} from "../src/i18n/catalog.js";

afterEach(() => {
  resetModuleCatalogs();
  vi.restoreAllMocks();
});

/** Loaders for `hu` and `en` that record that they ran and answer when told to. */
function held(
  owner: string,
  asked: string[],
  answer: (() => void)[],
): Record<string, CatalogLoader> {
  return Object.fromEntries(
    ["hu", "en"].map((language) => [
      `./${language}.json`,
      () =>
        new Promise<Catalog>((resolve) => {
          asked.push(`${owner}/${language}`);
          answer.push(() => resolve({ [`${owner}.title`]: `${owner} ${language}` }));
        }),
    ]),
  );
}

describe("loading the catalogs of a language", () => {
  it("asks for every file before any of them answers", async () => {
    const asked: string[] = [];
    const answer: (() => void)[] = [];
    registerKernelCatalogs(held("kernel", asked, answer));
    registerModuleCatalogs("one", held("one", asked, answer));
    registerModuleCatalogs("two", held("two", asked, answer));

    const loading = loadMessages("hu");
    await Promise.resolve();

    expect([...asked].sort()).toEqual([
      "kernel/en",
      "kernel/hu",
      "one/en",
      "one/hu",
      "two/en",
      "two/hu",
    ]);
    // The last one to answer must not decide which language wins.
    for (const release of answer.reverse()) release();
    await expect(loading).resolves.toMatchObject({ "one.title": "one hu", "two.title": "two hu" });
  });

  it("keeps the other files when one cannot be loaded", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => undefined);
    registerKernelCatalogs({
      "./en.json": () => Promise.resolve({ "shell.title": "Home" }),
      "./hu.json": () => Promise.reject(new Error("offline")),
    });
    registerModuleCatalogs("one", {
      "./en.json": () => Promise.resolve({ "one.title": "Title" }),
      "./hu.json": () => Promise.reject(new Error("offline")),
    });
    registerModuleCatalogs("two", {
      "./hu.json": () => Promise.resolve({ "two.title": "Cím" }),
    });

    await expect(loadMessages("hu")).resolves.toEqual({
      "shell.title": "Home",
      "one.title": "Title",
      "two.title": "Cím",
    });
    expect(warn).toHaveBeenCalledTimes(2);
  });
});
