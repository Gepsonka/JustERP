import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { JobsPage } from "../src/JobsPage.js";
import { phone, serve, show, type Call } from "./testkit.js";

afterEach(() => vi.unstubAllGlobals());

const JOB = {
  id: "1",
  status: "done",
  entity: "stock.Item",
  template: { en: "Item label", hu: "Cikkcímke" },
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
  // The texts of the module load on their own; the rows can be there first.
  await screen.findByRole("heading", { name: "Label print log" });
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

it("shows a card per print on a phone, in the reader's language", async () => {
  phone();
  serve({ "GET /api/v1/m/labels/jobs": [JOB, { ...JOB, id: "2", template: "Polc", own: false }] });
  show(<JobsPage />, "/", "*", "hu");
  await screen.findByRole("heading", { name: "Címkenyomtatási napló" });
  const [mine, other] = await screen.findAllByRole("listitem");
  expect(screen.queryByRole("table")).not.toBeInTheDocument();
  expect(mine).toHaveTextContent("Cikkcímke");
  expect(mine).toHaveTextContent("ZPL, 300 dpi");
  expect(
    await within(mine as HTMLElement).findByRole("button", { name: /Cikkcímke/ }),
  ).toBeVisible();
  expect(other).toHaveTextContent("Polc");
  expect(within(other as HTMLElement).queryByRole("button")).not.toBeInTheDocument();
});

it("continues a long log where the last page ended", async () => {
  const page = Array.from({ length: 50 }, (_, index) => ({
    ...JOB,
    id: String(index),
    created_at: `2026-12-24T10:00:${String(59 - index).padStart(2, "0")}Z`,
  }));
  const calls = serve({
    "GET /api/v1/m/labels/jobs": (call: Call) =>
      call.path.includes("before=") ? [{ ...JOB, id: "last", requested_by: "Zoé" }] : page,
  });
  const user = userEvent.setup();
  show(<JobsPage />);
  await user.click(await screen.findByRole("button", { name: "Show older" }));
  expect(await screen.findByText("Zoé")).toBeVisible();
  expect(decodeURIComponent(calls.at(-1)?.path ?? "")).toContain("before=2026-12-24T10:00:10Z");
  expect(screen.queryByRole("button", { name: "Show older" })).not.toBeInTheDocument();
});
