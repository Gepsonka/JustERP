import { I18nProvider } from "@justerp/engine";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactElement } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AnonymizationWizard } from "../src/AnonymizationWizard.js";
// Side-effect import: registers the module catalog loaders (issue 254 §5),
// so these tests prove the real load path, not a stubbed one.
import "../src/index.js";
import { mockApi, signIn } from "./server.js";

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
    const calls = mockApi((url, init) => {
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
    await waitFor(() => expect(screen.getByText("Status: Done")).toBeInTheDocument());
    expect(calls).toContain("POST /api/v1/m/compliance/anonymizations/preview");
    expect(calls).toContain("POST /api/v1/m/compliance/anonymizations/execute");
  });

  it("surfaces preview errors without executing", async () => {
    mockApi(() => 400);
    renderWizard(<AnonymizationWizard />);
    fireEvent.click(await screen.findByRole("button", { name: "Preview" }));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
  });

  it("rejects a wrong confirmation phrase without executing", async () => {
    const calls = mockApi((url) => {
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
    mockApi((url) => {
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

  const PREVIEW_URL = "/api/v1/m/compliance/anonymizations/preview";
  const EXECUTE = "POST /api/v1/m/compliance/anonymizations/execute";
  const DONE = { id: "run-1", status: "done", result: { entities: {} } };
  const named = (record: string) => ({
    ...PREVIEW,
    id: `run-${record}`,
    record: { id: record, name: record, title: `Person ${record}` },
  });

  async function type(label: string | RegExp, value: string): Promise<void> {
    fireEvent.change(await screen.findByLabelText(label), { target: { value } });
  }

  async function previewRecord(id: string): Promise<void> {
    await type("Entity", "t71.Person");
    await type("Document ID", id);
    fireEvent.click(screen.getByRole("button", { name: "Preview" }));
  }

  const nothingToExecute = (): void => {
    expect(screen.queryByLabelText("Dry-run preview")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Execute anonymization" })).not.toBeInTheDocument();
  };

  it("drops the previewed record as soon as the ID is another", async () => {
    const calls = mockApi((url) => (url === PREVIEW_URL ? named("A") : []));
    renderWizard(<AnonymizationWizard />);
    await previewRecord("A");
    await type(/ANONYMIZE 1 ROW/, "ANONYMIZE 1 ROW");
    await type("Document ID", "B");
    nothingToExecute();
    expect(calls).not.toContain(EXECUTE);
    // A new preview starts with an empty phrase.
    fireEvent.click(screen.getByRole("button", { name: "Preview" }));
    expect(await screen.findByLabelText(/ANONYMIZE 1 ROW/)).toHaveValue("");
  });

  it.each([
    ["the entity", () => type("Entity", "t71.Other")],
    ["the filters", () => type("Filters", "{}")],
    ["the attachments", () => Promise.resolve(void fireEvent.click(screen.getByRole("checkbox")))],
  ])("drops the preview when %s changes", async (_what, change) => {
    mockApi((url) => (url === PREVIEW_URL ? named("A") : []));
    renderWizard(<AnonymizationWizard />);
    await previewRecord("A");
    await screen.findByLabelText("Dry-run preview");
    await change();
    nothingToExecute();
  });

  it("ignores a preview that answers after the scope has changed", async () => {
    let answer: (response: Response) => void = () => undefined;
    const calls = mockApi((url) => (url === PREVIEW_URL ? "late" : []));
    const answered = vi.mocked(fetch);
    vi.stubGlobal("fetch", (url: string, init?: RequestInit) =>
      url === PREVIEW_URL
        ? new Promise<Response>((resolve) => {
            calls.push("asked");
            answer = resolve;
          })
        : answered(url, init),
    );
    renderWizard(<AnonymizationWizard />);
    await previewRecord("A");
    await waitFor(() => expect(calls).toContain("asked"));
    await type("Document ID", "B");
    await act(async () => {
      answer(Response.json(named("A")));
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    await waitFor(() => expect(screen.getByRole("button", { name: "Preview" })).toBeEnabled());
    nothingToExecute();
  });

  it("names the record, sends what was confirmed and only once", async () => {
    const bodies: unknown[] = [];
    const calls = mockApi((url, init) => {
      if (url === PREVIEW_URL) return named("A");
      if (url.endsWith("/execute")) {
        bodies.push(JSON.parse(init?.body as string));
        return DONE;
      }
      return [];
    });
    renderWizard(<AnonymizationWizard />);
    await previewRecord("A");
    const panel = await screen.findByLabelText("Dry-run preview");
    expect(panel).toHaveTextContent("Record: A — Person A");
    expect(panel).toHaveTextContent("1 row in 1 entity");
    await type(/ANONYMIZE 1 ROW/, "ANONYMIZE 1 ROW");
    fireEvent.click(screen.getByRole("button", { name: "Execute anonymization" }));
    expect(await screen.findByRole("alertdialog")).toHaveTextContent("Record: A — Person A");
    const now = screen.getByRole("button", { name: "Anonymize now" });
    act(() => {
      now.click();
      now.click();
    });
    expect(await screen.findByText("Status: Done")).toBeInTheDocument();
    expect(calls.filter((call) => call === EXECUTE)).toHaveLength(1);
    expect(bodies).toEqual([
      {
        run_id: "run-A",
        confirmation: "ANONYMIZE 1 ROW",
        scope: {
          kind: "document",
          entity: "t71.Person",
          document_id: "A",
          include_attachments: false,
        },
      },
    ]);
    nothingToExecute();
  });

  it("starts over when the session moves to another tenant", async () => {
    mockApi((url) => (url === PREVIEW_URL ? named("A") : []));
    renderWizard(<AnonymizationWizard />);
    await previewRecord("A");
    await screen.findByLabelText("Dry-run preview");
    act(() => signIn("tenant-2"));
    nothingToExecute();
    expect(await screen.findByLabelText("Document ID")).toHaveValue("");
  });
});
