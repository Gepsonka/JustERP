import type { ReactElement } from "react";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { I18nProvider } from "@justerp/engine";
import { SubjectRequest } from "../src/SubjectRequest.js";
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

function renderSubject(element: ReactElement): ReturnType<typeof render> {
  return render(<I18nProvider initialLanguage="en">{element}</I18nProvider>);
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

beforeEach(() => {
  vi.unstubAllGlobals();
});

describe("SubjectRequest", () => {
  it("exports one record and reports the finished job", async () => {
    const calls = mockFetch((url) => {
      if (url === "/api/v1/m/compliance/exports") return { id: "job-9", status: "queued" };
      if (url === "/api/v1/m/compliance/exports/job-9/run") {
        return { id: "job-9", status: "done" };
      }
      return 404;
    });
    renderSubject(<SubjectRequest />);
    fireEvent.change(await screen.findByLabelText("Entity"), {
      target: { value: "t71.Person" },
    });
    fireEvent.change(await screen.findByLabelText("Document ID"), {
      target: { value: "doc-1" },
    });
    fireEvent.click(await screen.findByRole("button", { name: "Export subject data" }));
    await waitFor(() =>
      expect(screen.getByText("Subject export ready: job-9")).toBeInTheDocument(),
    );
    expect(calls).toContain("POST /api/v1/m/compliance/exports");
    expect(calls).toContain("POST /api/v1/m/compliance/exports/job-9/run");
  });

  it("surfaces a forbidden backend as an error", async () => {
    mockFetch(() => 403);
    renderSubject(<SubjectRequest />);
    fireEvent.change(await screen.findByLabelText("Entity"), {
      target: { value: "t71.Person" },
    });
    fireEvent.change(await screen.findByLabelText("Document ID"), {
      target: { value: "doc-1" },
    });
    fireEvent.click(await screen.findByRole("button", { name: "Export subject data" }));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
  });
});
