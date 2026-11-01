import type { ReactElement } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { I18nProvider } from "@justerp/engine";
import { AnonymizationWizard } from "../src/AnonymizationWizard.js";
// Side-effect import: registers the module catalog loaders (issue 254 §5),
// so these tests prove the real load path, not a stubbed one.
import "../src/index.js";

function mockFetch(handler: (url: string, init?: RequestInit) => unknown): string[] {
  const calls: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn().mockImplementation((url: string, init?: RequestInit) => {
      calls.push(`${init?.method ?? "GET"} ${url}`);
      const payload = handler(url, init);
      const status = typeof payload === "number" ? payload : 200;
      const body = typeof payload === "number" ? {} : payload;
      return Promise.resolve({
        ok: status >= 200 && status < 300,
        status,
        json: () => Promise.resolve(body),
      });
    }),
  );
  return calls;
}

function renderWizard(element: ReactElement): ReturnType<typeof render> {
  return render(<I18nProvider initialLanguage="en">{element}</I18nProvider>);
}

beforeEach(() => {
  vi.unstubAllGlobals();
});

describe("AnonymizationWizard", () => {
  it("previews, confirms with the typed phrase and executes", async () => {
    const calls = mockFetch((url, init) => {
      if (url === "/api/v1/m/compliance/anonymizations/preview") {
        return {
          id: "run-1",
          status: "preview",
          confirmation: "ANONYMIZE 1 ROW",
          preview: { total_rows: 1, entities: { "t71.Person": { rows: 1, fields: {} } } },
        };
      }
      if (url === "/api/v1/m/compliance/anonymizations/execute") {
        expect(String(init?.body)).toContain("ANONYMIZE 1 ROW");
        return { id: "run-1", status: "done", result: { total_rows: 1 } };
      }
      return 404;
    });
    renderWizard(<AnonymizationWizard />);
    fireEvent.click(await screen.findByRole("button", { name: "Preview" }));
    const confirmation = await screen.findByLabelText(/ANONYMIZE 1 ROW/);
    fireEvent.change(confirmation, { target: { value: "ANONYMIZE 1 ROW" } });
    fireEvent.click(await screen.findByRole("button", { name: "Execute anonymization" }));
    await waitFor(() => expect(screen.getByRole("status")).toBeInTheDocument());
    expect(calls).toContain("POST /api/v1/m/compliance/anonymizations/preview");
    expect(calls).toContain("POST /api/v1/m/compliance/anonymizations/execute");
  });

  it("surfaces preview errors without executing", async () => {
    mockFetch(() => 400);
    renderWizard(<AnonymizationWizard />);
    fireEvent.click(await screen.findByRole("button", { name: "Preview" }));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
  });
});
