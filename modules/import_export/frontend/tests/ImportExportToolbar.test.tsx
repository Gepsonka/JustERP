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
  waitFor,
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
  reading: {
    decimal_sign: { value: ".", source: "language", matters: false, problem: null },
    date_order: { value: "mdy", source: "language", matters: false, problem: null },
    contradictions: [] as string[],
    hint: null as string | null,
    time_zone: null as string | null,
    columns: [],
  },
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

/** Instead of a body: half of the file arrives, then the connection breaks. */
const CUT_OFF = Symbol("cut off");

function halfAFile(): ReadableStream {
  return new ReadableStream({
    start(controller) {
      controller.enqueue(new TextEncoder().encode("Name,Em"));
      controller.error(new TypeError("Failed to fetch"));
    },
  });
}

/** Answer `"METHOD /path"` below the module's mount; returns what was asked. */
function serve(answers: Answers): string[] {
  const asked: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string, init?: RequestInit) => {
      const call = `${init?.method ?? "GET"} ${url.replace("/api/v1/import_export", "")}`;
      asked.push(call);
      const [status, body] = answers[call] ?? [404, { detail: "Unknown" }];
      const sent = body === CUT_OFF ? halfAFile() : JSON.stringify(body);
      return Promise.resolve(new Response(sent, { status }));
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

  it("says that the file broke off, in our words and not the browser's", async () => {
    serve({
      "POST /export/crm.Customer": [201, EXPORTED],
      "GET /export/crm.Customer/job-9": [200, { status: "done" }],
      "GET /export/crm.Customer/job-9/download": [200, CUT_OFF],
    });
    show();
    const dialog = await openDialog("Export");
    await userEvent.click(dialog.getByRole("button", { name: "Export" }));
    await userEvent.click(await dialog.findByRole("button", { name: "Download file" }));
    expect(await dialog.findByRole("alert")).toHaveTextContent(
      "The server's answer did not arrive. Try again.",
    );
    expect(dialog.getByRole("button", { name: "Download file" })).toBeEnabled();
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

  it.each([
    ["broke off", [200, CUT_OFF], "The server's answer did not arrive. Try again."],
    ["was refused", [403, {}], "You don't have permission to import into this list."],
  ] as const)("says why the error report %s", async (_, answer, sentence) => {
    serve({
      "POST /import/crm.Customer": [201, PREVIEW],
      "POST /import/crm.Customer/job-1/run": [200, { ...RUN, has_error_report: true }],
      "GET /import/crm.Customer/job-1/errors": [...answer],
    });
    show();
    const dialog = await openDialog("Import");
    await userEvent.upload(dialog.getByLabelText("Spreadsheet file"), new File(["a"], "a.csv"));
    await userEvent.click(dialog.getByRole("button", { name: "Upload and preview" }));
    await userEvent.click(await dialog.findByRole("button", { name: "Continue" }));
    await userEvent.click(dialog.getByRole("button", { name: "Run import" }));
    await userEvent.click(await dialog.findByRole("button", { name: "Download error report" }));
    expect(await dialog.findByRole("alert")).toHaveTextContent(sentence);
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
    expect(
      await dialog.findByText("a.csv: 1 column. 1 row checked, no problems found."),
    ).toBeVisible();
    await userEvent.click(dialog.getByRole("button", { name: "Continue" }));
    expect(client.getQueryState(list)?.isInvalidated).toBe(false);
    await userEvent.click(dialog.getByRole("button", { name: "Run import" }));
    expect(await dialog.findByText("1 created, 0 failed, of 1 rows.")).toBeVisible();
    expect(client.getQueryState(list)?.isInvalidated).toBe(true);
  });
});

describe("how the file writes numbers and dates", () => {
  /** An upload with one amount, as the server reads it with each decimal sign. */
  function amount(value: "," | "." | null, source: string, read: string | null): object {
    return {
      ...PREVIEW,
      reading: {
        ...PREVIEW.reading,
        decimal_sign: { value, source, matters: true, problem: null as string | null },
        contradictions: [] as string[],
        hint: null as string | null,
        columns: [
          { column: "Credit", field: "credit", values: [{ row: 2, written: "1,234", read }] },
        ],
      },
    };
  }

  /** Answers like `serve`, and collects the bodies that were sent. */
  function serveReading(first: object, again: [number, unknown]): Record<string, unknown>[] {
    const bodies: Record<string, unknown>[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn((url: string, init?: RequestInit) => {
        if (typeof init?.body === "string") {
          bodies.push(JSON.parse(init.body) as Record<string, unknown>);
        }
        const [status, body] = url.endsWith("/preview")
          ? again
          : url.endsWith("/run")
            ? [200, RUN]
            : [201, first];
        return Promise.resolve(new Response(JSON.stringify(body), { status }));
      }),
    );
    return bodies;
  }

  async function upload(): Promise<BoundFunctions<typeof queries>> {
    const dialog = await openDialog("Import");
    await userEvent.upload(dialog.getByLabelText("Spreadsheet file"), new File(["a"], "a.csv"));
    await userEvent.click(dialog.getByRole("button", { name: "Upload and preview" }));
    await dialog.findByRole("heading", { name: "Numbers and dates" });
    return dialog;
  }

  async function choose(dialog: BoundFunctions<typeof queries>, option: string): Promise<void> {
    await userEvent.click(dialog.getByRole("combobox", { name: "Numbers are written" }));
    await userEvent.click(await screen.findByRole("option", { name: option }));
  }

  it("shows what the values become, and reads them again in the chosen way", async () => {
    const bodies = serveReading(amount(".", "language", "1,234"), [
      200,
      amount(",", "chosen", "1.234"),
    ]);
    show();
    const dialog = await upload();
    const numbers = dialog.getByRole("combobox", { name: "Numbers are written" });
    expect(numbers).toHaveTextContent("With a decimal point (1234.56)");
    expect(numbers).toHaveAccessibleDescription(/The file does not show it/);
    // Nothing in the file is a date, so there is nothing to choose.
    expect(dialog.queryByRole("combobox", { name: "Dates are written" })).not.toBeInTheDocument();
    expect(dialog.getAllByRole("cell").map((cell) => cell.textContent)).toEqual(["1,234", "1,234"]);

    await choose(dialog, "With a decimal comma (1234,56)");
    expect(await dialog.findByRole("cell", { name: "1.234" })).toBeVisible();
    await userEvent.click(dialog.getByRole("button", { name: "Continue" }));
    await userEvent.click(dialog.getByRole("button", { name: "Run import" }));
    expect(await dialog.findByText("1 created, 0 failed, of 1 rows.")).toBeVisible();
    expect(bodies).toEqual([
      { column_mapping: PREVIEW.suggested_mapping, decimal_sign: ",", date_order: null },
      expect.objectContaining({ decimal_sign: ",", date_order: "mdy" }),
    ]);
  });

  it("names the zone of the times, and says where the clocks change", async () => {
    const note = "The clocks are set back then, so this time comes twice.";
    const values = [
      { row: 2, written: "2026-07-01 10:00", read: "July 1, 2026, 10:00 AM" },
      { row: 3, written: "2026-10-25 02:30", read: "October 25, 2026, 2:30 AM (UTC+2)", note },
    ];
    const reading = {
      ...PREVIEW.reading,
      time_zone: "America/New_York",
      columns: [{ column: "Due", field: "due_at", values }],
    };
    serveReading({ ...PREVIEW, reading }, [500, {}]);
    show();
    const dialog = await upload();
    expect(dialog.getByText(/^Times are shown in the time zone America\/New York\./)).toBeVisible();
    const cells = dialog.getAllByRole("cell").map((cell) => cell.textContent);
    expect(cells[1]).toBe("July 1, 2026, 10:00 AM");
    expect(cells[3]).toBe(`October 25, 2026, 2:30 AM (UTC+2)${note}`);
  });

  it("names no zone when the file has no times", async () => {
    serveReading(amount(".", "language", "1,234"), [500, {}]);
    show();
    const dialog = await upload();
    expect(dialog.queryByText(/time zone/)).not.toBeInTheDocument();
  });

  it("sends the suggested way when the person changes nothing", async () => {
    const bodies = serveReading(amount(",", "file", "1.234"), [500, {}]);
    show();
    const dialog = await upload();
    expect(dialog.getByText("Suggested from the file.")).toBeVisible();
    await userEvent.click(dialog.getByRole("button", { name: "Continue" }));
    await userEvent.click(dialog.getByRole("button", { name: "Run import" }));
    await dialog.findByText("1 created, 0 failed, of 1 rows.");
    expect(bodies).toEqual([expect.objectContaining({ decimal_sign: ",", date_order: "mdy" })]);
  });

  it("does not go on before the person decided", async () => {
    serveReading(amount(null, "undecided", null), [200, amount(",", "chosen", "1.234")]);
    show();
    const dialog = await upload();
    expect(dialog.getByRole("combobox", { name: "Numbers are written" })).toBeInvalid();
    expect(dialog.getByRole("cell", { name: "Can't be read" })).toBeVisible();
    expect(dialog.getByRole("button", { name: "Continue" })).toBeDisabled();
    await choose(dialog, "With a decimal comma (1234,56)");
    await waitFor(() => expect(dialog.getByRole("button", { name: "Continue" })).toBeEnabled());
  });

  it("says that the file contradicts itself, without advice that can't help", async () => {
    const preview = amount(null, "undecided", null) as typeof PREVIEW;
    const contradiction = "The numbers in this file are written in two ways.";
    const rows = [{ row: 2, values: {}, errors: [{ field: "credit", message: "Say how." }] }];
    serveReading(
      { ...preview, rows, reading: { ...preview.reading, contradictions: [contradiction] } },
      [500, {}],
    );
    show();
    const dialog = await upload();
    expect(dialog.getByRole("alert")).toHaveTextContent(contradiction);
    expect(dialog.getByRole("button", { name: "Continue" })).toBeDisabled();
    expect(dialog.queryByRole("combobox", { name: "Numbers are written" })).toBeNull();
    expect(dialog.queryByText(/Choose the right one|Say how|checked/)).not.toBeInTheDocument();
  });

  it("asks about two cells that may be one number", async () => {
    const preview = amount(",", "language", "1.234") as typeof PREVIEW;
    const hint = "In row 2, “1234” and “56” are in two columns.";
    serveReading({ ...preview, reading: { ...preview.reading, hint } }, [500, {}]);
    show();
    const dialog = await upload();
    expect(dialog.getByText(hint)).toBeVisible();
    expect(dialog.getByRole("button", { name: "Continue" })).toBeEnabled();
  });

  /** Answers of the new preview that the test gives when it wants to. */
  function serveLater(first: object): ((answer: Response | Error) => void)[] {
    const waiting: ((answer: Response | Error) => void)[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn((url: string) =>
        url.endsWith("/preview")
          ? new Promise<Response>((resolve, reject) => {
              waiting.push((answer) =>
                answer instanceof Error ? reject(answer) : resolve(answer),
              );
            })
          : Promise.resolve(new Response(JSON.stringify(first), { status: 201 })),
      ),
    );
    return waiting;
  }

  it("shows the choice at once, and waits for the values before it goes on", async () => {
    const waiting = serveLater(amount(".", "language", "1,234"));
    show();
    const dialog = await upload();
    expect(dialog.getByRole("button", { name: "Continue" })).toBeEnabled();
    await choose(dialog, "With a decimal comma (1234,56)");
    const numbers = dialog.getByRole("combobox", { name: "Numbers are written" });
    expect(numbers).toHaveTextContent("With a decimal comma (1234,56)");
    expect(numbers).not.toHaveAccessibleDescription();
    expect(dialog.getByText("Reading…")).toBeVisible();
    // The old values are not what this choice makes of the file.
    expect(dialog.queryByRole("cell")).not.toBeInTheDocument();
    expect(dialog.queryByText(/checked/)).not.toBeInTheDocument();
    expect(dialog.getByRole("button", { name: "Continue" })).toBeDisabled();
    waiting[0]?.(new Response(JSON.stringify(amount(",", "chosen", "1.234")), { status: 200 }));
    expect(await dialog.findByRole("cell", { name: "1.234" })).toBeVisible();
    expect(dialog.getByRole("button", { name: "Continue" })).toBeEnabled();
    expect(dialog.queryByText("Reading…")).not.toBeInTheDocument();
  });

  it("keeps the choice when reading again fails, and tries again", async () => {
    const waiting = serveLater(amount(".", "language", "1,234"));
    show();
    const dialog = await upload();
    await choose(dialog, "With a decimal comma (1234,56)");
    waiting[0]?.(new TypeError("Failed to fetch"));
    expect(await dialog.findByRole("alert")).toHaveTextContent(
      "The file could not be read again. Your choices are kept.",
    );
    const numbers = dialog.getByRole("combobox", { name: "Numbers are written" });
    expect(numbers).toHaveTextContent("With a decimal comma (1234,56)");
    expect(dialog.queryByRole("cell")).not.toBeInTheDocument();
    expect(dialog.getByRole("button", { name: "Continue" })).toBeDisabled();
    await userEvent.click(dialog.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(waiting).toHaveLength(2));
    waiting[1]?.(new Response(JSON.stringify(amount(",", "chosen", "1.234")), { status: 200 }));
    expect(await dialog.findByRole("cell", { name: "1.234" })).toBeVisible();
    expect(dialog.queryByRole("alert")).not.toBeInTheDocument();
    expect(dialog.getByRole("button", { name: "Continue" })).toBeEnabled();
  });

  it("does not go on with a way that the file disproves, and says why", async () => {
    const second = amount(".", "chosen", "1,234") as {
      reading: { decimal_sign: { problem: string | null } };
    };
    second.reading.decimal_sign.problem = "“1234,56” in row 3 is not written in this way.";
    const waiting = serveLater(amount(",", "file", "1.234"));
    show();
    const dialog = await upload();
    await choose(dialog, "With a decimal point (1234.56)");
    waiting[0]?.(new Response(JSON.stringify(second), { status: 200 }));
    expect(await dialog.findByRole("alert")).toHaveTextContent("“1234,56” in row 3");
    const numbers = dialog.getByRole("combobox", { name: "Numbers are written" });
    expect(numbers).toBeInvalid();
    expect(numbers).toHaveAccessibleDescription(/not written in this way/);
    expect(dialog.getByRole("button", { name: "Continue" })).toBeDisabled();
    // Choosing again takes the sentence away: it was about the other choice.
    await choose(dialog, "With a decimal comma (1234,56)");
    expect(numbers).not.toHaveAccessibleDescription(/not written in this way/);
  });

  it("does not take the choice for the next file", async () => {
    const bodies = serveReading(amount(".", "language", "1,234"), [
      200,
      amount(",", "chosen", "1.234"),
    ]);
    show();
    const dialog = await upload();
    await choose(dialog, "With a decimal comma (1234,56)");
    await dialog.findByRole("cell", { name: "1.234" });
    await userEvent.click(dialog.getByRole("button", { name: "Back" }));
    await userEvent.upload(dialog.getByLabelText("Spreadsheet file"), new File(["b"], "b.csv"));
    await userEvent.click(dialog.getByRole("button", { name: "Upload and preview" }));
    const numbers = await dialog.findByRole("combobox", { name: "Numbers are written" });
    expect(numbers).toHaveTextContent("With a decimal point (1234.56)");
    await userEvent.click(dialog.getByRole("button", { name: "Continue" }));
    await userEvent.click(dialog.getByRole("button", { name: "Run import" }));
    await dialog.findByText("1 created, 0 failed, of 1 rows.");
    expect(bodies.at(-1)).toMatchObject({ decimal_sign: "." });
  });

  it("counts the problems of the last reading, and marks what can't be read", async () => {
    const second = {
      ...amount(",", "chosen", null),
      validation: { rows_checked: 3, valid: 1, invalid: 2, row_errors: [] },
    };
    serveReading(amount(".", "language", "1,234"), [200, second]);
    show();
    const dialog = await upload();
    expect(dialog.getAllByRole("cell")[1]).not.toHaveClass("text-destructive");
    await choose(dialog, "With a decimal comma (1234,56)");
    expect(await dialog.findByText(/3 rows checked, 2 with problems\./)).toBeVisible();
    expect(dialog.getByRole("cell", { name: "Can't be read" })).toHaveClass("text-destructive");
    expect(dialog.getByRole("cell", { name: "1,234" })).not.toHaveClass("text-destructive");
  });

  it("does not go on with an old answer when reading again failed", async () => {
    serveReading(amount(".", "language", "1,234"), [404, {}]);
    show();
    const dialog = await upload();
    await choose(dialog, "With a decimal comma (1234,56)");
    expect(await dialog.findByRole("alert")).toHaveTextContent("Upload the file again.");
    expect(dialog.getByRole("button", { name: "Continue" })).toBeDisabled();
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
