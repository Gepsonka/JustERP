import { screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { JobsPage } from "../src/JobsPage.js";
import { serve, show } from "./testkit.js";

afterEach(() => vi.unstubAllGlobals());

const JOB = {
  id: "1",
  status: "done",
  entity: "stock.Item",
  template: "Item label",
  stock: "50 x 30 mm",
  format: "zpl",
  dpi: 300,
  labels: 12,
  document_count: 3,
  documents: [{ id: "a", title: "Screw" }],
  requested_by: "Eszter",
  created_at: "2026-12-24T10:00:00Z",
  finished_at: null,
  error: null,
  own: true,
};

it("logs who printed what and offers only one's own finished files", async () => {
  serve({
    "GET /api/v1/m/labels/jobs": [
      JOB,
      { ...JOB, id: "2", requested_by: "Bence", own: false },
      { ...JOB, id: "3", requested_by: "Kata", status: "failed", error: "too_heavy" },
    ],
  });
  show(<JobsPage />);
  const mine = (await screen.findByText("Eszter")).closest("tr") as HTMLElement;
  expect(mine).toHaveTextContent("Screw, 2 more");
  expect(mine).toHaveTextContent("ZPL, 300 dpi");
  expect(within(mine).getByRole("button", { name: "Download Item label" })).toBeVisible();
  for (const [name, text] of [
    ["Bence", "Done"],
    ["Kata", "Too much work for one print"],
  ] as const) {
    const row = screen.getByText(name).closest("tr") as HTMLElement;
    expect(row).toHaveTextContent(text);
    expect(within(row).queryByRole("button")).not.toBeInTheDocument();
  }
});
