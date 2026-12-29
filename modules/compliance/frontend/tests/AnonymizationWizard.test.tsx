import { I18nProvider, registerModuleCatalogs } from "@justerp/engine";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactElement } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AnonymizationWizard } from "../src/AnonymizationWizard.js";
// Side-effect import: registers the module catalog loaders (issue 254 §5),
// so these tests prove the real load path, not a stubbed one.
import "../src/index.js";
import { mockApi, signIn } from "./server.js";

// The module that keeps records gives the reason, from its own catalog.
registerModuleCatalogs("t71", {
  "en.json": () => Promise.resolve({ default: { "t71.reason": "the law requires it" } }),
  "hu.json": () => Promise.resolve({ default: { "t71.reason": "a törvény előírja" } }),
});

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
  it("names the entities made in the app that a run does not reach", async () => {
    const leftOut = { entities_left_out: ["custom.Patient"] };
    mockApi((url) => {
      if (url.endsWith("/anonymizations/preview")) return { ...PREVIEW, ...leftOut };
      if (url.endsWith("/anonymizations/execute")) {
        return { id: "run-1", status: "done", result: { entities: {}, ...leftOut } };
      }
      return 404;
    });
    renderWizard(<AnonymizationWizard />);
    fireEvent.click(await screen.findByRole("button", { name: "Preview" }));
    const preview = await screen.findByLabelText("Dry-run preview");
    expect(preview).toHaveTextContent("Not included: custom.Patient.");
    fireEvent.change(await screen.findByLabelText(/ANONYMIZE 1 ROW/), {
      target: { value: "ANONYMIZE 1 ROW" },
    });
    fireEvent.click(await screen.findByRole("button", { name: "Execute anonymization" }));
    expect(await screen.findByRole("alertdialog")).toHaveTextContent("custom.Patient");
    fireEvent.click(await screen.findByRole("button", { name: "Anonymize now" }));
    const result = await screen.findByLabelText("Anonymization result");
    expect(result).toHaveTextContent("Not included: custom.Patient.");
  });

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

  it.each([
    [
      "en",
      /also deletes every finished export/,
      /files of Import and export stay/,
      "Anonymize now",
    ],
    ["hu", /összes kész exportját/, /megmaradnak: Importálás és exportálás/, "Anonimizálás most"],
  ])("says in %s which files go and which stay", async (language, go, stay, confirm) => {
    const files_left = ["import_export"];
    mockApi((url) =>
      url.endsWith("/preview")
        ? { ...PREVIEW, files_left }
        : {
            id: "run-1",
            status: "done",
            result: { total_rows: 1, entities: {}, files_left, saved_filters_deleted: 2 },
          },
    );
    render(
      <I18nProvider initialLanguage={language}>
        <AnonymizationWizard />
      </I18nProvider>,
    );
    fireEvent.click(await screen.findByRole("button", { name: /^(Preview|Előnézet)$/ }));
    expect(await screen.findByText(go)).toBeInTheDocument();
    expect(screen.getByText(stay)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText(/ANONYMIZE 1 ROW/), {
      target: { value: "ANONYMIZE 1 ROW" },
    });
    fireEvent.click(
      screen.getByRole("button", { name: /^(Execute anonymization|Anonimizálás végrehajtása)$/ }),
    );
    expect(await screen.findByRole("alertdialog")).toHaveTextContent(go);
    fireEvent.click(screen.getByRole("button", { name: confirm }));
    const result = await screen.findByRole("region", {
      name: /^(Anonymization result|Anonimizálás eredménye)$/,
    });
    expect(result).toHaveTextContent(stay);
    expect(result).toHaveTextContent(/2 (saved list filters .* were deleted|mentett listaszűrő)/);
  });

  it.each([
    [
      "en",
      /2 records stay as they were issued.*SINV-1: until Dec 31, 2036 \(the law requires it\).*and 1 more/,
      /records of Invoicing are not reached/,
      /2 issued records stay for as long as the law requires\./,
      "Anonymize now",
    ],
    [
      "hu",
      /2 rekord a kiállításkori.*SINV-1, a megőrzés vége: 2036\. dec\. 31\. \(a törvény előírja\).*és még 1/,
      /rekordjai kimaradnak: Számlázás/,
      /2 kiállított rekord addig megmarad/,
      "Anonimizálás most",
    ],
  ])("names in %s the records that are kept", async (language, kept, off, count, confirm) => {
    const invoices = {
      rows: 0,
      fields: {},
      kept_rows: 2,
      kept: [{ id: "i1", name: "SINV-1", until: "2036-12-31", reason: "t71.reason" }],
    };
    const entities = { ...PREVIEW.preview.entities, "invoicing.SalesInvoice": invoices };
    const modules_off = ["invoicing"];
    mockApi((url) =>
      url.endsWith("/preview")
        ? { ...PREVIEW, modules_off, preview: { total_rows: 1, entities } }
        : { id: "run-1", status: "done", result: { total_rows: 1, entities, modules_off } },
    );
    render(
      <I18nProvider initialLanguage={language}>
        <AnonymizationWizard />
      </I18nProvider>,
    );
    fireEvent.click(await screen.findByRole("button", { name: /^(Preview|Előnézet)$/ }));
    const preview = await screen.findByRole("region", {
      name: /^(Dry-run preview|.*előnézet.*)$/i,
    });
    await waitFor(() => expect(preview).toHaveTextContent(kept));
    expect(preview).toHaveTextContent(off);
    fireEvent.change(screen.getByLabelText(/ANONYMIZE 1 ROW/), {
      target: { value: "ANONYMIZE 1 ROW" },
    });
    fireEvent.click(
      screen.getByRole("button", { name: /^(Execute anonymization|Anonimizálás végrehajtása)$/ }),
    );
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog).toHaveTextContent(count);
    expect(dialog).toHaveTextContent(off);
    fireEvent.click(screen.getByRole("button", { name: confirm }));
    const result = await screen.findByRole("region", {
      name: /^(Anonymization result|Anonimizálás eredménye)$/,
    });
    expect(result).toHaveTextContent(kept);
    expect(result).toHaveTextContent(off);
  });

  it.each([
    ["en", /also removes 4 values of deleted custom fields \(grade, hobby\)/],
    ["hu", /törölt egyéni mezők 4 értékét is eltávolítja .*\(grade, hobby\)/],
  ])("says in %s how many values of deleted custom fields go", async (language, text) => {
    const entities = {
      "t71.Person": { rows: 1, fields: { email: 1 }, deleted_fields: { grade: 1 } },
      "t71.Line": { rows: 2, fields: {}, deleted_fields: { grade: 2, hobby: 1 } },
    };
    mockApi(() => ({ ...PREVIEW, preview: { total_rows: 3, entities } }));
    render(
      <I18nProvider initialLanguage={language}>
        <AnonymizationWizard />
      </I18nProvider>,
    );
    fireEvent.click(await screen.findByRole("button", { name: /^(Preview|Előnézet)$/ }));
    expect(await screen.findByText(text)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText(/ANONYMIZE 1 ROW/), {
      target: { value: "ANONYMIZE 1 ROW" },
    });
    fireEvent.click(
      screen.getByRole("button", { name: /^(Execute anonymization|Anonimizálás végrehajtása)$/ }),
    );
    expect(await screen.findByRole("alertdialog")).toHaveTextContent(text);
  });

  it("says nothing about deleted custom fields when they left no values", async () => {
    mockApi(() => PREVIEW);
    renderWizard(<AnonymizationWizard />);
    fireEvent.click(await screen.findByRole("button", { name: "Preview" }));
    await screen.findByLabelText(/ANONYMIZE 1 ROW/);
    expect(screen.queryByText(/deleted custom field/)).not.toBeInTheDocument();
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

  /** Answers `url` only when the returned function is called. */
  function held(url: string): (response: Response) => Promise<void> {
    let resolve: (response: Response) => void = () => undefined;
    const answered = vi.mocked(fetch);
    vi.stubGlobal("fetch", (asked: string, init?: RequestInit) =>
      asked.endsWith(url)
        ? new Promise<Response>((done) => {
            resolve = done;
          })
        : answered(asked, init),
    );
    return (response) =>
      act(async () => {
        resolve(response);
        await new Promise((done) => setTimeout(done, 0));
      });
  }

  async function confirmExecute(): Promise<void> {
    await type(/ANONYMIZE 1 ROW/, "ANONYMIZE 1 ROW");
    fireEvent.click(screen.getByRole("button", { name: "Execute anonymization" }));
    fireEvent.click(await screen.findByRole("button", { name: "Anonymize now" }));
  }

  it("drops the preview when the kind of scope changes", async () => {
    mockApi((url) => (url === PREVIEW_URL ? named("A") : []));
    // jsdom lacks it, and the open list calls it.
    Element.prototype.scrollIntoView = () => undefined;
    renderWizard(<AnonymizationWizard />);
    await previewRecord("A");
    await screen.findByLabelText("Dry-run preview");
    fireEvent.click(screen.getByRole("combobox", { name: "Scope" }));
    fireEvent.click(await screen.findByRole("option", { name: /subject/i }));
    nothingToExecute();
  });

  it("drops a refusal that answers after the scope has changed", async () => {
    mockApi(() => []);
    const answer = held("/preview");
    renderWizard(<AnonymizationWizard />);
    await previewRecord("A");
    await type("Document ID", "B");
    await answer(Response.json({ detail: "No such record A" }, { status: 404 }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Preview" })).toBeEnabled());
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("locks the scope while an execute runs", async () => {
    mockApi((url) => (url === PREVIEW_URL ? named("A") : []));
    const answer = held("/execute");
    renderWizard(<AnonymizationWizard />);
    await previewRecord("A");
    await confirmExecute();
    for (const label of ["Scope", "Entity", "Document ID", "Filters", /attachments/i]) {
      expect(screen.getByLabelText(label)).toBeDisabled();
    }
    expect(screen.getByRole("button", { name: "Preview" })).toBeDisabled();
    await answer(Response.json(DONE));
    expect(screen.getByLabelText("Document ID")).toBeEnabled();
  });

  it("shows the run's result when the answer to an execute is lost", async () => {
    mockApi((url) => {
      if (url === PREVIEW_URL) return named("A");
      if (url.endsWith("/anonymizations/run-A")) return { ...DONE, id: "run-A" };
      return [];
    });
    const answered = vi.mocked(fetch);
    vi.stubGlobal("fetch", (url: string, init?: RequestInit) =>
      url.endsWith("/execute")
        ? Promise.reject(new TypeError("Failed to fetch"))
        : answered(url, init),
    );
    renderWizard(<AnonymizationWizard />);
    await previewRecord("A");
    await confirmExecute();
    expect(await screen.findByText("Status: Done")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    nothingToExecute();
  });

  it("keeps the preview and says so when a lost execute did not run", async () => {
    mockApi((url) => {
      if (url === PREVIEW_URL) return named("A");
      if (url.endsWith("/execute")) return new Response("", { status: 502 });
      return { ...named("A"), status: "preview" };
    });
    renderWizard(<AnonymizationWizard />);
    await previewRecord("A");
    await confirmExecute();
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Execute anonymization" })).toBeInTheDocument();
  });
});
