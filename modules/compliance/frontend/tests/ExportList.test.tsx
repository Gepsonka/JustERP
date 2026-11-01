import type { ReactElement } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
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

beforeEach(() => {
  vi.unstubAllGlobals();
});

describe("ExportList", () => {
  it("lists exports and downloads the finished file", async () => {
    mockFetch((url) => {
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
    } finally {
      click.mockRestore();
    }
  });

  it("shows the empty state when there are no exports", async () => {
    mockFetch(() => []);
    renderList(<ExportList />);
    expect(await screen.findByText("No exports yet.")).toBeInTheDocument();
  });
});
