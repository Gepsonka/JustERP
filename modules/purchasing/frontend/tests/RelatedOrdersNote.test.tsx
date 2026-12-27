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

const FOUND = { count: 1, more: false, total: "5", currency: "HUF", days: 30 };

function answer(body: unknown, ok = true): ReturnType<typeof vi.fn> {
  const fetcher = vi
    .fn()
    .mockImplementation(() => Promise.resolve(Response.json(body, { status: ok ? 200 : 403 })));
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
    const fetcher = answer({ ...FOUND, count: 2, total: "185000" });
    show(WAITING);
    const note = await screen.findByText(/2 other orders to this supplier/);
    expect(note).toHaveTextContent("in the last 30 days, together HUF 185,000");
    expect(String(fetcher.mock.calls[0]?.[0])).toMatch(
      /\/api\/v1\/purchasing\/orders\/o1\/related$/,
    );
  });

  it("says that there are more than it counted", async () => {
    answer({ ...FOUND, count: 100, more: true });
    show(WAITING);
    const note = await screen.findByText(/100\+ other orders/);
    expect(note).toHaveTextContent("together HUF 5+");
  });

  it("says so when the total or the supplier is hidden", async () => {
    answer({ ...FOUND, count: 2, total: null });
    show(WAITING);
    expect(await screen.findByText(/2 other orders/)).toHaveTextContent(
      "in the last 30 days. The total is not available.",
    );
    answer({ ...FOUND, count: null, total: null });
    show(WAITING);
    expect(await screen.findByText(/you may not see the supplier/)).toHaveRole("note");
  });

  it("stays away without other orders, without the right, and in other states", async () => {
    const none = answer({ ...FOUND, count: 0 });
    show(WAITING);
    await waitFor(() => expect(none).toHaveBeenCalled());
    const refused = answer({}, false);
    show(WAITING);
    await waitFor(() => expect(refused).toHaveBeenCalled());
    const idle = answer(FOUND);
    show({ ...WAITING, workflowState: "Draft" });
    show({ ...WAITING, workflowState: "Approved", docstatus: 1 });
    expect(idle).not.toHaveBeenCalled();
    expect(screen.queryByRole("note")).not.toBeInTheDocument();
  });
});
