import { useSessionStore } from "@justerp/engine";
import { toast, Toaster } from "@justerp/ui";
import { act, cleanup, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { type JSX, useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { PrintBatchButton } from "../src/PrintBatchButton.js";
import { MAX_POLLS } from "../src/usePrint.js";
import { API, type Asked, features, json, mockApi, pass, press, show } from "./helpers.js";

const BATCH_URL = `${API}/batches/batch-1`;
const QUEUED = {
  batch_id: "batch-1",
  status: "queued",
  total: 2,
  done: 0,
  error: null,
  download_url: null,
};
const FORMATS = [
  { id: "fmt-1", title: "Standard", is_default: true },
  { id: "fmt-2", title: "Short", is_default: false },
];

beforeEach(() => {
  features("printing.render");
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function printing(batch: () => unknown = () => QUEUED, formats: unknown[] = FORMATS): Asked[] {
  return mockApi((url) => {
    if (url.startsWith(`${API}/formats/choices?`)) return json(formats);
    if (url.endsWith("/preview")) return json({ html: "<p>first</p>" });
    if (url === `${API}/batches/render`) return json(QUEUED, 202);
    if (url === BATCH_URL) return json(batch());
    return json({ title: "not found" }, 404);
  });
}

async function openDialog(documentIds = ["a", "b"]): Promise<void> {
  show(<PrintBatchButton entity="crm.Customer" documentIds={documentIds} />);
  await userEvent.click(await screen.findByRole("button", { name: "Print" }));
}

const queued = (asked: Asked[]): unknown[] =>
  asked.filter(({ url }) => url === `${API}/batches/render`).map(({ body }) => body);

const DONE = { ...QUEUED, status: "done", done: 2, download_url: "https://files.example/b.pdf" };

/** The bar of a list: it goes away with the selection. */
function Bar(): JSX.Element {
  const [rows, setRows] = useState(["a", "b"]);
  return (
    <>
      <button onClick={() => setRows(["b", "a"])}>Sort</button>
      <button onClick={() => setRows(["a", "b", "c"])}>Select more</button>
      <button onClick={() => setRows([])}>Clear</button>
      {rows.length > 0 ? <PrintBatchButton entity="crm.Customer" documentIds={rows} /> : null}
      <Toaster />
    </>
  );
}

/** Start a print in the bar and close the window; the clock is held then. */
async function printInBar(): Promise<void> {
  show(<Bar />);
  await userEvent.click(await screen.findByRole("button", { name: "Print" }));
  vi.useFakeTimers();
  await press("Download PDF");
  await press("Close");
}

describe("a print whose selection is gone", () => {
  beforeEach(() => {
    useSessionStore.setState({ tenantId: "tenant-1" });
  });

  afterEach(() => {
    toast.dismiss();
    useSessionStore.getState().clearSession();
  });

  it("still brings the file and says so", async () => {
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    let answer: unknown = QUEUED;
    printing(() => answer);
    await printInBar();
    await press("Clear");
    await pass(2);
    expect(click).not.toHaveBeenCalled();
    answer = DONE;
    await pass(2);
    expect(click).toHaveBeenCalledTimes(1);
    expect(screen.getByText("The file is ready.")).toBeInTheDocument();
  });

  it("still says why it failed", async () => {
    printing(() => ({ ...QUEUED, status: "failed", error: "too_heavy" }));
    await printInBar();
    await press("Clear");
    await pass(2);
    expect(screen.getByText("Print failed")).toBeInTheDocument();
    expect(screen.getByText(/Print fewer documents at once/)).toBeInTheDocument();
  });

  it("can still be asked about when it takes long", async () => {
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    let answer: unknown = QUEUED;
    const asked = printing(() => answer);
    await printInBar();
    await press("Clear");
    await pass(MAX_POLLS + 60);
    expect(asked.filter(({ url }) => url === BATCH_URL)).toHaveLength(MAX_POLLS);
    answer = DONE;
    await press("Check again");
    await pass(1);
    expect(click).toHaveBeenCalledTimes(1);
    expect(queued(asked)).toHaveLength(1);
  });

  it("is dropped without a word when the person signs out", async () => {
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    const asked = printing(() => DONE);
    await printInBar();
    await press("Clear");
    act(() => useSessionStore.getState().clearSession());
    await pass(5);
    expect(asked.filter(({ url }) => url === BATCH_URL)).toHaveLength(0);
    expect(click).not.toHaveBeenCalled();
    expect(screen.queryByText("The file is ready.")).toBeNull();
  });

  it("does not speak for the next selection", async () => {
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    let answer: unknown = QUEUED;
    printing(() => answer);
    await printInBar();
    await press("Select more");
    // The new rows have no print yet; the file of the old ones still comes.
    await press("Print");
    expect(screen.getByRole("dialog", { name: "Print 3 documents" })).toBeInTheDocument();
    answer = DONE;
    await pass(1);
    expect(click).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("dialog")).not.toHaveTextContent("The file is ready.");
  });

  it.each([
    ["ended", { ...QUEUED, status: "failed", error: "too_heavy" }, "Print failed"],
    ["waiting", QUEUED, "Print not ready yet"],
  ])("forgets an %s print when other rows are selected", async (_, answer, label) => {
    printing(() => answer);
    await printInBar();
    await pass(MAX_POLLS + 1);
    // The same rows in another order are the same selection.
    await press("Sort");
    expect(screen.getByRole("button", { name: label })).toBeInTheDocument();
    await press("Select more");
    expect(screen.queryByRole("button", { name: label })).toBeNull();
    await press("Print");
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByRole("button", { name: "Check again" })).toBeNull();
  });
});

describe("PrintBatchButton", () => {
  it("prints the selected rows into one PDF, with progress, and downloads it", async () => {
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    let answer: unknown = { ...QUEUED, status: "rendering", done: 1 };
    const asked = printing(() => answer);
    await openDialog();
    expect(screen.getByRole("dialog", { name: "Print 2 documents" })).toBeInTheDocument();
    vi.useFakeTimers();
    await press("Download PDF");
    await pass(1);
    expect(screen.getByRole("dialog")).toHaveTextContent("Printing… (1/2)");
    answer = { ...QUEUED, status: "done", done: 2, download_url: "https://files.example/b.pdf" };
    await pass(1);
    expect(click).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("dialog")).toHaveTextContent("The file is ready.");
    expect(queued(asked)).toEqual([
      { entity: "crm.Customer", document_ids: ["a", "b"], mode: "combined", format_id: "fmt-1" },
    ]);
  });

  it("packs one PDF per document into a ZIP, in the chosen format", async () => {
    const asked = printing();
    await openDialog();
    await userEvent.click(screen.getByRole("combobox", { name: "Format" }));
    await userEvent.click(await screen.findByRole("option", { name: "Short" }));
    await userEvent.click(
      screen.getByRole("radio", { name: "A ZIP file with one PDF per document" }),
    );
    await userEvent.click(screen.getByRole("button", { name: "Download ZIP" }));
    await waitFor(() =>
      expect(queued(asked)).toEqual([
        { entity: "crm.Customer", document_ids: ["a", "b"], mode: "zip", format_id: "fmt-2" },
      ]),
    );
  });

  it("previews the first of the selected documents", async () => {
    const asked = printing();
    await openDialog(["b", "a"]);
    expect(await screen.findByTitle("Print preview")).toHaveAttribute("srcdoc", "<p>first</p>");
    expect(asked.find(({ url }) => url.endsWith("/preview"))?.body).toEqual({
      entity: "crm.Customer",
      document_id: "b",
    });
  });

  it("asks for no kind of file when one row is selected", async () => {
    printing();
    await openDialog(["a"]);
    expect(screen.getByRole("dialog", { name: "Print 1 document" })).toBeInTheDocument();
    expect(screen.queryByRole("radio")).toBeNull();
  });

  it("stops asking after a while and says so", async () => {
    const asked = printing();
    await openDialog();
    vi.useFakeTimers();
    await press("Download PDF");
    await pass(MAX_POLLS + 60);
    expect(asked.filter(({ url }) => url === BATCH_URL)).toHaveLength(MAX_POLLS);
    expect(screen.getByRole("dialog")).toHaveTextContent("taking longer than usual");
    expect(screen.getByRole("button", { name: "Check again" })).toBeInTheDocument();
  });

  it("forgets a failure when something else is chosen", async () => {
    printing(() => ({ ...QUEUED, status: "failed", error: "too_heavy" }));
    await openDialog();
    vi.useFakeTimers();
    await press("Download PDF");
    await pass(1);
    expect(screen.getByRole("alert")).toHaveTextContent("Print fewer documents at once");
    vi.useRealTimers();
    await userEvent.click(
      screen.getByRole("radio", { name: "A ZIP file with one PDF per document" }),
    );
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getByRole("button", { name: "Download ZIP" })).toBeInTheDocument();
  });

  it("shows nothing without a format or the print right", async () => {
    const asked = printing(undefined, []);
    show(<PrintBatchButton entity="crm.Customer" documentIds={["a"]} />);
    await waitFor(() => expect(asked).toHaveLength(1));
    await act(async () => {});
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("shows and asks nothing where PDFs cannot be made", async () => {
    features();
    const asked = printing();
    show(<PrintBatchButton entity="crm.Customer" documentIds={["a"]} />);
    await act(async () => {});
    expect(screen.queryByRole("button")).toBeNull();
    expect(asked).toHaveLength(0);
  });
});
