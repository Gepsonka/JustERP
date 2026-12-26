import { I18nProvider } from "@justerp/engine";
import { render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { OrderActions } from "../src/OrderActions.js";
// Side-effect import: registers the module catalog loaders.
import "../src/index.js";

it("shows both notes on a waiting order without a limit", async () => {
  const related = { count: 1, more: false, total: "5", currency: "HUF", days: 30 };
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue({ ok: true, status: 200, json: () => Promise.resolve(related) }),
  );
  render(
    <I18nProvider initialLanguage="en">
      <OrderActions
        entity="purchasing.PurchaseOrder"
        documentId="o1"
        doc={{ approval_limit_cents: null }}
        docstatus={0}
        workflowState="Pending Approval"
      />
    </I18nProvider>,
  );
  expect(await screen.findByText(/Reject an order that already waits/)).toHaveRole("alert");
  expect(await screen.findByText(/1 other order to this supplier/)).toHaveRole("note");
});
