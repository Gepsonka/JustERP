import { I18nProvider, setTimeZone } from "@justerp/engine";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { PrintLogList } from "../src/PrintLogList.js";
// Registers the module's texts, as the app does.
import "../src/index.js";

function renderLog(): void {
  render(
    <I18nProvider initialLanguage="en">
      <PrintLogList />
    </I18nProvider>,
  );
}

describe("PrintLogList", () => {
  beforeEach(() => {
    vi.unstubAllGlobals();
  });

  afterEach(() => {
    cleanup();
    setTimeZone(null);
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
                created_at: "2026-01-01T23:30:00+00:00",
              },
            ]),
            { status: 200, headers: { "content-type": "application/json" } },
          ),
      ),
    );
    setTimeZone("Europe/Budapest");
    renderLog();
    expect(await screen.findByText("Print Log")).toBeInTheDocument();
    expect(await screen.findByText("crm.Customer")).toBeInTheDocument();
    expect(screen.getByText(/format v2/)).toBeInTheDocument();
    expect(screen.getByText(/^Jan 2, 2026, 12:30\sAM$/)).toBeInTheDocument();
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
    renderLog();
    expect(await screen.findByRole("alert")).toBeInTheDocument();
  });
});
