import { I18nProvider } from "@justerp/engine";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactElement } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { SubjectRequest } from "../src/SubjectRequest.js";
// Side-effect import: registers the module catalog loaders (issue 254 §5),
// so these tests prove the real load path, not a stubbed one.
import "../src/index.js";
import { mockApi, signIn } from "./server.js";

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
    const calls = mockApi((url) => {
      if (url === "/api/v1/m/compliance/exports") return { id: "job-9", status: "queued" };
      if (url === "/api/v1/m/compliance/exports/job-9/run") {
        return { id: "job-9", status: "done", manifest: {} };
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

  it("surfaces a refused export", async () => {
    mockApi((_url, init) => (init?.method === "POST" ? 409 : []));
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

  it("forgets the finished export when the record or the tenant changes", async () => {
    mockApi((url) => {
      if (url === "/api/v1/m/compliance/exports") return { id: "job-9", status: "queued" };
      return { id: "job-9", status: "done", manifest: {} };
    });
    renderSubject(<SubjectRequest />);
    const fill = async (id: string): Promise<void> => {
      fireEvent.change(await screen.findByLabelText("Entity"), {
        target: { value: "t71.Person" },
      });
      fireEvent.change(screen.getByLabelText("Document ID"), { target: { value: id } });
    };
    const exported = async (): Promise<void> => {
      fireEvent.click(screen.getByRole("button", { name: "Export subject data" }));
      await screen.findByRole("button", { name: "Download JSON" });
    };
    await fill("doc-1");
    await exported();
    fireEvent.change(screen.getByLabelText("Document ID"), { target: { value: "doc-2" } });
    expect(screen.queryByRole("button", { name: "Download JSON" })).not.toBeInTheDocument();
    await exported();
    act(() => signIn("tenant-2"));
    expect(screen.queryByRole("button", { name: "Download JSON" })).not.toBeInTheDocument();
    expect(await screen.findByLabelText("Document ID")).toHaveValue("");
  });

  it("offers the finished subject file as a download", async () => {
    const calls = mockApi((url) => {
      if (url === "/api/v1/m/compliance/exports") return { id: "job-9", status: "queued" };
      if (url === "/api/v1/m/compliance/exports/job-9/run") {
        return { id: "job-9", status: "done", manifest: {} };
      }
      if (url === "/api/v1/m/compliance/exports/job-9/download") {
        return new Response('{"format":"justerp-subject-export"}', {
          status: 200,
          headers: {
            "content-type": "application/json",
            "content-disposition": 'attachment; filename="subject-x.json"',
          },
        });
      }
      return 404;
    });
    // Only the two object-URL calls jsdom lacks: `URL` itself stays real.
    vi.stubGlobal(
      "URL",
      class extends URL {
        static override createObjectURL = vi.fn(() => "blob:subject");
        static override revokeObjectURL = vi.fn();
      },
    );
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    try {
      renderSubject(<SubjectRequest />);
      fireEvent.change(await screen.findByLabelText("Entity"), {
        target: { value: "t71.Person" },
      });
      fireEvent.change(await screen.findByLabelText("Document ID"), {
        target: { value: "doc-1" },
      });
      fireEvent.click(await screen.findByRole("button", { name: "Export subject data" }));
      fireEvent.click(await screen.findByRole("button", { name: "Download JSON" }));
      await waitFor(() => expect(click).toHaveBeenCalled());
      expect(calls).toContain("GET /api/v1/m/compliance/exports/job-9/download");
      const anchor = click.mock.instances[0] as HTMLAnchorElement;
      expect(anchor.download).toBe("subject-x.json");
    } finally {
      click.mockRestore();
    }
  });

  it("drops an export that finishes after the ID has changed, and names the person", async () => {
    let finish: (response: Response) => void = () => undefined;
    let held = true;
    mockApi((url) => (url.endsWith("/run") ? "" : { id: "job-9", status: "queued" }));
    const answered = vi.mocked(fetch);
    const done = (): Response =>
      Response.json({
        id: "job-9",
        status: "done",
        manifest: {},
        record: { id: "doc-1", name: "P-1", title: "Dora" },
      });
    const asked: string[] = [];
    vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
      if (!url.endsWith("/run")) return answered(url, init);
      asked.push(url);
      if (!held) return Promise.resolve(done());
      return new Promise<Response>((resolve) => {
        finish = resolve;
      });
    });
    renderSubject(<SubjectRequest />);
    fireEvent.change(await screen.findByLabelText("Entity"), {
      target: { value: "t71.Person" },
    });
    fireEvent.change(screen.getByLabelText("Document ID"), { target: { value: "doc-1" } });
    const start = screen.getByRole("button", { name: "Export subject data" });
    fireEvent.click(start);
    await waitFor(() => expect(asked).toHaveLength(1));
    fireEvent.change(screen.getByLabelText("Document ID"), { target: { value: "doc-2" } });
    await act(async () => {
      finish(done());
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    await waitFor(() => expect(start).toBeEnabled());
    expect(screen.queryByRole("button", { name: "Download JSON" })).not.toBeInTheDocument();

    held = false;
    fireEvent.click(start);
    expect(await screen.findByText("Record: P-1 — Dora")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Download JSON" })).toBeInTheDocument();
  });
});
