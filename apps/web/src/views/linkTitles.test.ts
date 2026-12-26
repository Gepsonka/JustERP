import type { FieldDef } from "@justerp/engine";
import { http, HttpResponse } from "msw";
import { beforeEach, describe, expect, it } from "vitest";
import { server } from "../test/msw/server.js";
import { ITEM, itemMeta } from "../test/orderFixtures.js";
import { testQueryClient } from "../test/render.js";
import { fetchTitles, linkTarget, loadLinkTitle, type MetaSource } from "./linkTitles.js";

/** What the list endpoint hands out: only records the user may read. */
const READABLE: Record<string, unknown>[] = [
  { id: "bolt", item_name: "Bolt M8" },
  { id: "nut", item_name: "Nut M8" },
  { id: "blank", item_name: "" },
];

let asked: string[][];
let source: MetaSource;

beforeEach(() => {
  asked = [];
  source = { queryClient: testQueryClient(), language: "en" };
  server.use(
    http.get(`/api/v1/meta/${ITEM}`, () => HttpResponse.json(itemMeta)),
    http.get(`/api/v1/resource/${ITEM}`, ({ request }) => {
      const filter = JSON.parse(new URL(request.url).searchParams.get("filters") ?? "{}") as {
        value: string[];
      };
      asked.push(filter.value);
      const items = READABLE.filter(({ id }) => filter.value.includes(id as string));
      return HttpResponse.json({ items, next_cursor: null });
    }),
  );
});

describe("loadLinkTitle", () => {
  it("asks once for all links that show up together", async () => {
    const ids = ["bolt", "nut", "bolt"];
    const titles = await Promise.all(ids.map((id) => loadLinkTitle(ITEM, id, source)));
    expect(titles).toEqual(["Bolt M8", "Nut M8", "Bolt M8"]);
    expect(asked).toEqual([["bolt", "nut"]]);
  });

  it("knows a hidden record from one without a name", async () => {
    expect(await loadLinkTitle(ITEM, "secret", source)).toBeNull();
    expect(await loadLinkTitle(ITEM, "blank", source)).toBe("");
  });

  it.each([403, 404])("takes a %i for the whole entity as hidden", async (status) => {
    server.use(
      http.get(`/api/v1/resource/${ITEM}`, () => HttpResponse.json({ title: "No" }, { status })),
    );
    expect(await loadLinkTitle(ITEM, "bolt", source)).toBeNull();
  });

  it("does not take a broken server for a hidden record", async () => {
    server.use(
      http.get(`/api/v1/resource/${ITEM}`, () =>
        HttpResponse.json({ title: "Oops" }, { status: 500 }),
      ),
    );
    await expect(loadLinkTitle(ITEM, "bolt", source)).rejects.toThrow("Oops");
  });
});

describe("fetchTitles", () => {
  it("splits long lists of ids", async () => {
    const ids = Array.from({ length: 201 }, (_, index) => `id-${index}`);
    await fetchTitles(ITEM, [...ids, "nut"], source);
    expect(asked.map((chunk) => chunk.length)).toEqual([100, 100, 2]);
  });
});

describe("linkTarget", () => {
  it("reads the target where the metadata keeps it", () => {
    const field = { name: "item", type: "link" } as FieldDef;
    expect(linkTarget({ ...field, target: ITEM })).toBe(ITEM);
    expect(linkTarget({ ...field, options: { target: ITEM } })).toBe(ITEM);
    expect(linkTarget(field)).toBeNull();
    expect(linkTarget({ ...field, type: "data", target: ITEM })).toBeNull();
  });
});
