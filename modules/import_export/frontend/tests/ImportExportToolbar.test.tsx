import {
  I18nProvider,
  MY_FILES_KEY,
  resourceKeys,
  useI18n,
  useSessionStore,
} from "@justerp/engine";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  cleanup,
  render,
  screen,
  within,
  type BoundFunctions,
  type queries,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { JSX } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import "../src/index.js";
import { ImportExportToolbar } from "../src/ImportExportToolbar.js";

const ENTITY = "crm.Customer";
const COLUMNS = [
  { name: "customer_name", label: "Customer name" },
  { name: "email", label: "Email" },
];
const PREVIEW = {
  job: { id: "job-1" },
  columns: ["Customer name"],
  suggested_mapping: { "Customer name": "customer_name" },
  fields: [{ name: "customer_name", label: "Customer name", type: "data", required: true }],
  rows: [],
  validation: { valid: 1, invalid: 0 },
};
const RUN = {
  job_id: "job-1",
  status: "done",
  summary: { created: 1, updated: 0, failed: 0, total: 1, truncated_report: false },
  has_error_report: false,
};
const EXPORTED = {
  job_id: "job-9",
  status: "done",
  summary: { rows: 2, format: "csv", truncated: false },
};

type Answers = Record<string, [status: number, body: unknown]>;

/** Answer `"METHOD /path"` below the module's mount; returns what was asked. */
function serve(answers: Answers): string[] {
  const asked: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string, init?: RequestInit) => {
      const call = `${init?.method ?? "GET"} ${url.replace("/api/v1/import_export", "")}`;
      asked.push(call);
      const [status, body] = answers[call] ?? [404, { detail: "Unknown" }];
      return Promise.resolve(new Response(JSON.stringify(body), { status }));
    }),
  );
  return asked;
}

/** Shows once the catalogs are there; before that there are no buttons at all. */
function Ready(): JSX.Element | null {
  return useI18n().ready ? <p>Import and export</p> : null;
}

function show(
  props: { canImport?: boolean; canExport?: boolean } = { canImport: true, canExport: true },
  language = "en",
): QueryClient {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <I18nProvider initialLanguage={language}>
        <Ready />
        <ImportExportToolbar entity={ENTITY} entityLabel="Customer" columns={COLUMNS} {...props} />
      </I18nProvider>
    </QueryClientProvider>,
  );
  return client;
}

async function openDialog(button: string): Promise<BoundFunctions<typeof queries>> {
  await userEvent.click(await screen.findByRole("button", { name: button }));
  return within(await screen.findByRole("dialog"));
}

beforeEach(() => {
  useSessionStore.setState({ tenantId: "tenant-1", accessToken: "test" });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("the toolbar", () => {
  it.each([
    [true, true, ["Import", "Export"]],
    [true, false, ["Import"]],
    [false, true, ["Export"]],
    [false, false, []],
  ])(
    "offers what the server allows (import %s, export %s)",
    async (canImport, canExport, names) => {
      show({ canImport, canExport });
      await screen.findByText("Import and export");
      expect(screen.queryAllByRole("button").map((button) => button.textContent)).toEqual(names);
    },
  );

  it("offers no export when the list says nothing about it", async () => {
    show({});
    expect(await screen.findByRole("button", { name: "Import" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Export" })).not.toBeInTheDocument();
  });
});

describe("exporting", () => {
  it("asks for a column instead of exporting all of them", async () => {
    const asked = serve({});
    show();
    const dialog = await openDialog("Export");
    for (const { label } of COLUMNS) {
      await userEvent.click(dialog.getByRole("checkbox", { name: label }));
    }
    expect(dialog.getByRole("alert")).toHaveTextContent("Choose at least one column.");
    expect(dialog.getByRole("button", { name: "Export" })).toBeDisabled();
    await userEvent.click(dialog.getByRole("checkbox", { name: "Email" }));
    expect(dialog.getByRole("button", { name: "Export" })).toBeEnabled();
    expect(asked).toEqual([]);
  });

  it("says that the person may not export", async () => {
    serve({ "POST /export/crm.Customer": [403, { detail: "no" }] });
    show();
    const dialog = await openDialog("Export");
    await userEvent.click(dialog.getByRole("button", { name: "Export" }));
    expect(await dialog.findByRole("alert")).toHaveTextContent(
      "You don't have permission to export these records.",
    );
  });

  it("says that the file is gone when a right was lost since", async () => {
    serve({
      "POST /export/crm.Customer": [201, EXPORTED],
      "GET /export/crm.Customer/job-9": [200, { status: "done" }],
    });
    const client = show();
    client.setQueryData(MY_FILES_KEY, { pages: [] });
    const dialog = await openDialog("Export");
    await userEvent.click(dialog.getByRole("button", { name: "Export" }));
    expect(await dialog.findByText("Exported 2 rows as CSV.")).toBeInTheDocument();
    // The page "My files" lists it from now on.
    expect(client.getQueryState(MY_FILES_KEY)?.isInvalidated).toBe(true);
    await userEvent.click(dialog.getByRole("button", { name: "Download file" }));
    expect(await dialog.findByRole("alert")).toHaveTextContent(
      "This file is no longer available to you. Export again.",
    );
    // The same choices once more, instead of a file that never opens again.
    await userEvent.click(dialog.getByRole("button", { name: "Export again" }));
    expect(await dialog.findByRole("button", { name: "Download file" })).toBeEnabled();
    expect(dialog.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("offers a new export when the status says that the file is not available", async () => {
    serve({
      "POST /export/crm.Customer": [201, EXPORTED],
      "GET /export/crm.Customer/job-9": [200, { status: "expired", available: false }],
    });
    show();
    const dialog = await openDialog("Export");
    await userEvent.click(dialog.getByRole("button", { name: "Export" }));
    expect(await dialog.findByRole("button", { name: "Export again" })).toBeEnabled();
    expect(dialog.getByRole("alert")).toHaveTextContent("no longer available");
    expect(dialog.queryByRole("button", { name: "Download file" })).not.toBeInTheDocument();
  });

  it("asks for patience while personal data is being anonymized", async () => {
    const details = { reason: "anonymizing", retryable: true };
    serve({ "POST /export/crm.Customer": [409, { detail: "busy", details }] });
    show();
    const dialog = await openDialog("Export");
    await userEvent.click(dialog.getByRole("button", { name: "Export" }));
    expect(await dialog.findByRole("alert")).toHaveTextContent(
      "Personal data is being anonymized. Try again in a moment.",
    );
  });
});

describe("importing", () => {
  it("says that a file is missing", async () => {
    const asked = serve({});
    show();
    const dialog = await openDialog("Import");
    await userEvent.click(dialog.getByRole("button", { name: "Upload and preview" }));
    expect(dialog.getByRole("alert")).toHaveTextContent("Choose a file first.");
    expect(dialog.getByLabelText("Spreadsheet file")).toBeInvalid();
    expect(asked).toEqual([]);
    await userEvent.upload(dialog.getByLabelText("Spreadsheet file"), new File(["a"], "a.csv"));
    expect(dialog.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("refreshes the list behind it", async () => {
    serve({
      "POST /import/crm.Customer": [201, PREVIEW],
      "POST /import/crm.Customer/job-1/run": [200, RUN],
    });
    const client = show();
    const list = resourceKeys.list(ENTITY, {});
    client.setQueryData(list, { items: [] });
    const dialog = await openDialog("Import");
    await userEvent.upload(dialog.getByLabelText("Spreadsheet file"), new File(["a"], "a.csv"));
    await userEvent.click(dialog.getByRole("button", { name: "Upload and preview" }));
    expect(await dialog.findByText("a.csv: 1 column. 1 sample row looks valid.")).toBeVisible();
    await userEvent.click(dialog.getByRole("button", { name: "Continue" }));
    expect(client.getQueryState(list)?.isInvalidated).toBe(false);
    await userEvent.click(dialog.getByRole("button", { name: "Run import" }));
    expect(await dialog.findByText("1 created, 0 failed, of 1 rows.")).toBeVisible();
    expect(client.getQueryState(list)?.isInvalidated).toBe(true);
  });
});

describe("in Hungarian", () => {
  it("shows both dialogs translated", async () => {
    serve({});
    show(undefined, "hu");
    const exporting = await openDialog("Exportálás");
    expect(exporting.getByRole("heading", { name: "Customer exportálása" })).toBeVisible();
    expect(exporting.getByText(/A listát a jelenlegi sorrendben exportálja/)).toBeVisible();
    await userEvent.keyboard("{Escape}");
    const importing = await openDialog("Importálás");
    await userEvent.click(importing.getByRole("button", { name: "Feltöltés és előnézet" }));
    expect(importing.getByRole("alert")).toHaveTextContent("Előbb válasszon ki egy fájlt.");
  });
});
