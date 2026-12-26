import { I18nProvider } from "@justerp/engine";
import { render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { RelatedOrdersNote } from "../src/RelatedOrdersNote.js";
// Side-effect import: registers the module catalog loaders.
import "../src/index.js";

const WAITING = {
  entity: "purchasing.PurchaseOrder",
  documentId: "o1",
  doc: { supplier: "s1" },
  docstatus: 0 as const,
  workflowState: "Pending Approval",
};

function answer(body: unknown, ok = true): ReturnType<typeof vi.fn> {
  const fetcher = vi
    .fn()
    .mockResolvedValue({ ok, status: ok ? 200 : 403, json: () => Promise.resolve(body) });
  vi.stubGlobal("fetch", fetcher);
  return fetcher;
}

function show(props: Parameters<typeof RelatedOrdersNote>[0]): void {
  render(
    <I18nProvider initialLanguage="en">
      <RelatedOrdersNote {...props} />
    </I18nProvider>,
  );
}

beforeEach(() => {
  vi.unstubAllGlobals();
});

describe("RelatedOrdersNote", () => {
  it("tells the approver what else goes to the supplier", async () => {
    const fetcher = answer({
      items: [{ approval_cents: 9_000_000 }, { approval_cents: 9_500_000 }],
      next_cursor: null,
    });
    show(WAITING);
    const note = await screen.findByText(/2 other orders from this supplier/);
    expect(note).toHaveTextContent("in the last 30 days, together 185,000.00");
    const url = new URL(String(fetcher.mock.calls[0]?.[0]), "http://test");
    const filters = JSON.parse(url.searchParams.get("filters") ?? "{}") as {
      and: { field: string; op: string; value: unknown }[];
    };
    expect(filters.and).toContainEqual({ field: "supplier", op: "=", value: "s1" });
    expect(filters.and).toContainEqual({ field: "id", op: "!=", value: "o1" });
  });

  it("stays away without other orders, without the right, and in other states", async () => {
    const none = answer({ items: [], next_cursor: null });
    show(WAITING);
    await waitFor(() => expect(none).toHaveBeenCalled());
    const refused = answer({}, false);
    show(WAITING);
    await waitFor(() => expect(refused).toHaveBeenCalled());
    const idle = answer({ items: [{ approval_cents: 1 }], next_cursor: null });
    show({ ...WAITING, workflowState: "Draft" });
    show({ ...WAITING, workflowState: "Approved", docstatus: 1 });
    expect(idle).not.toHaveBeenCalled();
    expect(screen.queryByRole("note")).not.toBeInTheDocument();
  });
});
