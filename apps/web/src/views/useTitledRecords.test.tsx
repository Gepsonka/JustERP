import type { Document, FieldDef } from "@justerp/engine";
import { screen, waitFor } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import { server } from "../test/msw/server.js";
import { ITEM, itemMeta, itemRecords } from "../test/orderFixtures.js";
import { renderWithProviders } from "../test/render.js";
import { useTitledRecords } from "./useTitledRecords.js";

const FIELDS: FieldDef[] = [{ name: "item", type: "link", target: ITEM }];
const FIRST: Document[] = [{ id: "1", item: "item-bolt" }];
const MORE: Document[] = [...FIRST, { id: "2", item: "item-nut" }];

function Rows({ records }: { records: Document[] }) {
  return <p>{useTitledRecords(FIELDS, records).map(({ item }) => `${String(item)};`)}</p>;
}

describe("useTitledRecords", () => {
  it("keeps the titles on the screen while more records load theirs", async () => {
    let answer = (): void => undefined;
    server.use(
      http.get(`/api/v1/meta/${ITEM}`, () => HttpResponse.json(itemMeta)),
      http.get(`/api/v1/resource/${ITEM}`, async ({ request }) => {
        const both = request.url.includes("item-nut");
        if (both) await new Promise<void>((done) => (answer = done));
        return HttpResponse.json({
          items: both ? itemRecords : itemRecords.slice(0, 1),
          next_cursor: null,
        });
      }),
    );
    const { rerender } = renderWithProviders(<Rows records={FIRST} />);
    await screen.findByText("Bolt M8;");

    rerender(<Rows records={MORE} />);
    expect(screen.getByText("Bolt M8;…;")).toBeInTheDocument();
    await waitFor(() => {
      answer();
      expect(screen.getByText("Bolt M8;Nut M8;")).toBeInTheDocument();
    });
  });
});
