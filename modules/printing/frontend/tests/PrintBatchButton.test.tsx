import { act, cleanup, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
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
