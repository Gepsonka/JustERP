import type { ReactElement } from "react";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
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

const PREVIEW = {
  id: "run-1",
  status: "preview",
  confirmation: "ANONYMIZE 1 ROW",
  preview: { total_rows: 1, entities: { "t71.Person": { rows: 1, fields: { email: 1 } } } },
};

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

beforeEach(() => {
  vi.unstubAllGlobals();
});

describe("AnonymizationWizard", () => {
  it("previews, confirms with the typed phrase and executes", async () => {
    const calls = mockFetch((url, init) => {
      if (url === "/api/v1/m/compliance/anonymizations/preview") return PREVIEW;
      if (url === "/api/v1/m/compliance/anonymizations/execute") {
        expect(init?.body).toContain("ANONYMIZE 1 ROW");
        return { id: "run-1", status: "done", result: { total_rows: 1, entities: {} } };
      }
      return 404;
    });
    renderWizard(<AnonymizationWizard />);
    // Step 1 is current; execute stays disabled until the phrase matches.
    expect(await screen.findByText("1. Scope")).toHaveAttribute("aria-current", "step");
    fireEvent.click(await screen.findByRole("button", { name: "Preview" }));
    // The preview moves focus to itself and names the typed phrase.
    const panel = await screen.findByLabelText("Dry-run preview");
    await waitFor(() => expect(document.activeElement).toBe(panel));
    const confirmation = await screen.findByLabelText(/ANONYMIZE 1 ROW/);
    const execute = await screen.findByRole("button", { name: "Execute anonymization" });
    expect(execute).toBeDisabled();
    fireEvent.change(confirmation, { target: { value: "ANONYMIZE 1 ROW" } });
    const enabled = await screen.findByRole("button", { name: "Execute anonymization" });
    expect(enabled).toBeEnabled();
    fireEvent.click(enabled);
    fireEvent.click(await screen.findByRole("button", { name: "Anonymize now" }));
    await waitFor(() => expect(screen.getByText("Status: done")).toBeInTheDocument());
    expect(calls).toContain("POST /api/v1/m/compliance/anonymizations/preview");
    expect(calls).toContain("POST /api/v1/m/compliance/anonymizations/execute");
  });

  it("surfaces preview errors without executing", async () => {
    mockFetch(() => 400);
    renderWizard(<AnonymizationWizard />);
    fireEvent.click(await screen.findByRole("button", { name: "Preview" }));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
  });

  it("rejects a wrong confirmation phrase without executing", async () => {
    const calls = mockFetch((url) => {
      if (url === "/api/v1/m/compliance/anonymizations/preview") return PREVIEW;
      return 400;
    });
    renderWizard(<AnonymizationWizard />);
    fireEvent.click(await screen.findByRole("button", { name: "Preview" }));
    const confirmation = await screen.findByLabelText(/ANONYMIZE 1 ROW/);
    fireEvent.change(confirmation, { target: { value: "anonymize 1 row" } });
    // Disabled until the phrase matches exactly: nothing to execute with.
    expect(await screen.findByRole("button", { name: "Execute anonymization" })).toBeDisabled();
    expect(calls).not.toContain("POST /api/v1/m/compliance/anonymizations/execute");
  });

  it("surfaces a stale preview conflict", async () => {
    mockFetch((url) => {
      if (url === "/api/v1/m/compliance/anonymizations/preview") return PREVIEW;
      return 409;
    });
    renderWizard(<AnonymizationWizard />);
    fireEvent.click(await screen.findByRole("button", { name: "Preview" }));
    const confirmation = await screen.findByLabelText(/ANONYMIZE 1 ROW/);
    fireEvent.change(confirmation, { target: { value: "ANONYMIZE 1 ROW" } });
    fireEvent.click(await screen.findByRole("button", { name: "Execute anonymization" }));
    fireEvent.click(await screen.findByRole("button", { name: "Anonymize now" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toBeInTheDocument();
    expect(alert).toHaveTextContent(/409|changed|stale/i);
  });
});
