import type { ReactElement } from "react";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { I18nProvider } from "@justerp/engine";
import { ExportList } from "../src/ExportList.js";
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
      // A real Response already carries ok/status/headers/blob for the
      // download branch; plain payloads become JSON link bodies.
      if (typeof payload === "object" && payload !== null && "__response" in payload) {
        return Promise.resolve((payload as { __response: Response }).__response);
      }
      const status = typeof payload === "number" ? payload : 200;
      const body = typeof payload === "number" ? {} : payload;
      return Promise.resolve({
        ok: status >= 200 && status < 300,
        status,
        headers: { get: () => null },
        blob: () => Promise.resolve(new Blob([JSON.stringify(body)])),
        json: () => Promise.resolve(body),
      });
    }),
  );
  return calls;
}

function renderList(element: ReactElement): ReturnType<typeof render> {
  return render(<I18nProvider initialLanguage="en">{element}</I18nProvider>);
}

const JOBS = [
  {
    id: "job-1",
    kind: "full",
    status: "done",
    params: {},
    total_entities: 4,
    done_entities: 4,
    row_counts: {},
    manifest: {},
    result_name: null,
    file_size: 10,
    file_sha256: "abc",
    download_count: 0,
    max_downloads: null,
    error: null,
    expires_at: "2026-01-01T00:00:00+00:00",
    created_at: "2026-01-01T00:00:00+00:00",
  },
];

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

beforeEach(() => {
  vi.unstubAllGlobals();
});

describe("ExportList", () => {
  it("lists exports and downloads the finished file", async () => {
    const calls = mockFetch((url) => {
      if (url === "/api/v1/m/compliance/exports") return JOBS;
      if (url === "/api/v1/m/compliance/exports/job-1/download") {
        return { url: "https://files.example/job-1.zip", expires_in: 900 };
      }
      return 404;
    });
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    try {
      renderList(<ExportList />);
      fireEvent.click(await screen.findByRole("button", { name: "Download" }));
      await waitFor(() => expect(click).toHaveBeenCalled());
      expect(calls).toContain("GET /api/v1/m/compliance/exports");
    } finally {
      click.mockRestore();
    }
  });

  it("downloads a subject job as a file, not a link", async () => {
    const subject = { ...JOBS[0], kind: "subject", result_name: "subject-x.json" };
    mockFetch((url) => {
      if (url === "/api/v1/m/compliance/exports") return [subject];
      if (url === "/api/v1/m/compliance/exports/job-1/download") {
        return {
          __response: new Response('{"format":"justerp-subject-export"}', {
            status: 200,
            headers: {
              "content-type": "application/json",
              "content-disposition": 'attachment; filename="subject-x.json"',
            },
          }),
        };
      }
      return 404;
    });
    const created: string[] = [];
    vi.stubGlobal("URL", {
      createObjectURL: vi.fn((blob: Blob) => {
        created.push("blob");
        return `blob:${(blob as Blob).size}`;
      }),
      revokeObjectURL: vi.fn(),
    });
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    try {
      renderList(<ExportList />);
      fireEvent.click(await screen.findByRole("button", { name: "Download" }));
      await waitFor(() => expect(click).toHaveBeenCalled());
      expect(created).toEqual(["blob"]);
      const anchor = click.mock.instances[0] as unknown as HTMLAnchorElement;
      expect(anchor.download).toBe("subject-x.json");
      expect(anchor.href).toContain("blob:");
    } finally {
      click.mockRestore();
    }
  });

  it("stages and runs a new export, then deletes it", async () => {
    let listed: unknown = [];
    const calls = mockFetch((url, init) => {
      const method = init?.method ?? "GET";
      if (url === "/api/v1/m/compliance/exports" && method === "GET") return listed;
      if (url === "/api/v1/m/compliance/exports") return { ...JOBS[0], status: "queued" };
      if (url === "/api/v1/m/compliance/exports/job-1/run") {
        listed = [{ ...JOBS[0], status: "done" }];
        return { ...JOBS[0], status: "done" };
      }
      if (url === "/api/v1/m/compliance/exports/job-1") {
        listed = [];
        return { ...JOBS[0], status: "expired" };
      }
      return 404;
    });
    renderList(<ExportList />);
    expect(await screen.findByText("No exports yet.")).toBeInTheDocument();
    fireEvent.click(await screen.findByRole("button", { name: "New full export" }));
    await waitFor(() => expect(calls).toContain("POST /api/v1/m/compliance/exports/job-1/run"));
    fireEvent.click(await screen.findByRole("button", { name: "Delete file" }));
    await waitFor(() => expect(calls).toContain("DELETE /api/v1/m/compliance/exports/job-1"));
  });

  it("shows the empty state when there are no exports", async () => {
    mockFetch(() => []);
    renderList(<ExportList />);
    expect(await screen.findByText("No exports yet.")).toBeInTheDocument();
  });

  it("surfaces a forbidden backend as an error, not an unhandled rejection", async () => {
    const errors: unknown[] = [];
    const onUnhandled = (event: PromiseRejectionEvent): void => {
      errors.push(event.reason);
    };
    window.addEventListener("unhandledrejection", onUnhandled);
    try {
      mockFetch(() => 403);
      renderList(<ExportList />);
      expect(await screen.findByRole("alert")).toBeInTheDocument();
      await waitFor(() => expect(errors).toEqual([]));
    } finally {
      window.removeEventListener("unhandledrejection", onUnhandled);
    }
  });
});
