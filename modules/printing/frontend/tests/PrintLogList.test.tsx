import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { PrintLogList } from "../src/PrintLogList.js";

describe("PrintLogList", () => {
  beforeEach(() => {
    vi.unstubAllGlobals();
  });

  afterEach(() => {
    cleanup();
  });

  it("lists who printed what with format versions", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(
            JSON.stringify([
              {
                id: "log-1",
                entity: "crm.Customer",
                document_id: "doc-1",
                format_id: "fmt-1",
                format_version: 2,
                output_kind: "pdf",
                requested_by: "user-1",
                created_at: "2026-01-01",
              },
            ]),
            { status: 200, headers: { "content-type": "application/json" } },
          ),
      ),
    );
    render(<PrintLogList />);
    expect(await screen.findByText("Print Log")).toBeInTheDocument();
    expect(await screen.findByText("crm.Customer")).toBeInTheDocument();
    expect(screen.getByText(/format v2/)).toBeInTheDocument();
  });

  it("surfaces a forbidden log instead of failing silently", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(JSON.stringify({ title: "forbidden" }), {
            status: 403,
            headers: { "content-type": "application/json" },
          }),
      ),
    );
    render(<PrintLogList />);
    expect(await screen.findByRole("alert")).toBeInTheDocument();
  });
});
