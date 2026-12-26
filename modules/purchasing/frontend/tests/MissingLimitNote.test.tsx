import { I18nProvider } from "@justerp/engine";
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { MissingLimitNote } from "../src/MissingLimitNote.js";
// Side-effect import: registers the module catalog loaders.
import "../src/index.js";

function show(limit: number | null | undefined, workflowState = "Pending Approval"): void {
  render(
    <I18nProvider initialLanguage="en">
      <MissingLimitNote
        entity="purchasing.PurchaseOrder"
        documentId="o1"
        doc={limit === undefined ? {} : { approval_limit_cents: limit }}
        docstatus={0}
        workflowState={workflowState}
      />
    </I18nProvider>,
  );
}

describe("MissingLimitNote", () => {
  it("says what to do with a waiting order that has no limit", async () => {
    show(null);
    expect(await screen.findByText(/Reject an order that already waits/)).toHaveRole("alert");
  });

  it("stays away when there is a limit, and in other states", () => {
    show(10_000_000);
    show(-1);
    show(undefined);
    show(null, "Draft");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});
