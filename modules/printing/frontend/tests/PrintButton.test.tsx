import { MY_FILES_KEY } from "@justerp/engine";
import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from "vitest";
import { PrintButton } from "../src/PrintButton.js";
import { MAX_POLLS } from "../src/usePrint.js";
import { API, type Asked, features, json, mockApi, pass, press, show } from "./helpers.js";

const STANDARD = { id: "fmt-1", title: "Standard", is_default: true };
const SHORT = { id: "fmt-2", title: "Short", is_default: false };
const JOB_URL = `${API}/jobs/job-1`;
const QUEUED = { job_id: "job-1", status: "queued", error: null, download_url: null };
const FILE = "https://files.example/1";

let click: MockInstance<() => void>;

beforeEach(() => {
  features("printing.render");
  click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  click.mockRestore();
});

interface Server {
  formats?: unknown[];
  render?: () => Response;
  job?: () => unknown;
  preview?: () => Response;
  html?: () => Response;
}

function printing(server: Server = {}): Asked[] {
  const page = json({ html: "<p>Acme</p>" });
  return mockApi((url) => {
    if (url.startsWith(`${API}/formats/choices?`)) return json(server.formats ?? [STANDARD]);
    if (url.endsWith("/preview")) return server.preview?.() ?? page.clone();
    if (url.endsWith("/html")) return server.html?.() ?? page.clone();
    if (url.endsWith("/render")) return server.render?.() ?? json(QUEUED, 202);
    if (url === JOB_URL) return json(server.job?.() ?? QUEUED);
    return json({ title: "not found" }, 404);
  });
}

const to = (asked: Asked[], end: string): Asked[] => asked.filter(({ url }) => url.endsWith(end));

const button = <PrintButton entity="crm.Customer" documentId="doc-1" />;

/** Open the dialog, hold the clock and print. */
async function print(open = "Print", submit = "Download PDF", language = "en"): Promise<void> {
  show(button, language);
  await userEvent.click(await screen.findByRole("button", { name: open }));
  vi.useFakeTimers();
  await press(submit);
}

describe("PrintButton", () => {
  it("puts a print on the page My files as soon as it is ordered", async () => {
    printing();
    const client = show(button);
    client.setQueryData(MY_FILES_KEY, { pages: [] });
    await userEvent.click(await screen.findByRole("button", { name: "Print" }));
    expect(client.getQueryState(MY_FILES_KEY)?.isInvalidated).toBe(false);
    await userEvent.click(screen.getByRole("button", { name: "Download PDF" }));
    await waitFor(() => expect(client.getQueryState(MY_FILES_KEY)?.isInvalidated).toBe(true));
  });

  it("asks what this person can print this document with", async () => {
    const asked = printing();
    show(button);
    await screen.findByRole("button", { name: "Print" });
    expect(asked.map(({ url }) => url)).toEqual([
      `${API}/formats/choices?entity=crm.Customer&document_id=doc-1`,
    ]);
  });

  it("shows nothing without a format to print with", async () => {
    const asked = printing({ formats: [] });
    show(button);
    await waitFor(() => expect(asked).toHaveLength(1));
    await act(async () => {});
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("shows nothing when printing cannot be reached", async () => {
    const asked = mockApi(() => json({ title: "Not found" }, 404));
    show(button);
    await waitFor(() => expect(asked).toHaveLength(1));
    await act(async () => {});
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("previews the document in a frame that runs no scripts", async () => {
    const asked = printing();
    show(button);
    await userEvent.click(await screen.findByRole("button", { name: "Print" }));
    const frame = await screen.findByTitle("Print preview");
    expect(frame).toHaveAttribute("srcdoc", "<p>Acme</p>");
    expect(frame).toHaveAttribute("sandbox", "");
    expect(to(asked, "/fmt-1/preview")[0]?.body).toEqual({
      entity: "crm.Customer",
      document_id: "doc-1",
    });
  });

  it("says why there is no preview, and loads it again", async () => {
    let answer = json(
      {
        title: "Invalid request",
        detail: "template error: line 3",
        details: { reason: "template_error" },
      },
      400,
    );
    printing({ preview: () => answer });
    show(button);
    await userEvent.click(await screen.findByRole("button", { name: "Print" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("The print format does not fit this document.");
    expect(alert).not.toHaveTextContent("line 3");
    answer = json({ html: "<p>mended</p>" });
    await userEvent.click(screen.getByRole("button", { name: "Load the preview again" }));
    expect(await screen.findByTitle("Print preview")).toHaveAttribute("srcdoc", "<p>mended</p>");
  });

  it("gives up a preview nobody waits for any more", async () => {
    printing();
    const answered = globalThis.fetch;
    const previews: AbortSignal[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn((url: string, init?: RequestInit) => {
        if (!url.endsWith("/preview") || !init?.signal) return answered(url, init);
        previews.push(init.signal);
        return new Promise<Response>(() => {});
      }),
    );
    show(button);
    await userEvent.click(await screen.findByRole("button", { name: "Print" }));
    await waitFor(() => expect(previews).toHaveLength(1));
    expect(previews[0]?.aborted).toBe(false);
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(previews[0]?.aborted).toBe(true));
  });

  it("previews the document as it is now each time the window opens", async () => {
    let page = "<p>Acme</p>";
    const asked = printing({ preview: () => json({ html: page }) });
    show(button);
    await userEvent.click(await screen.findByRole("button", { name: "Print" }));
    expect(await screen.findByTitle("Print preview")).toHaveAttribute("srcdoc", "<p>Acme</p>");
    await userEvent.keyboard("{Escape}");
    page = "<p>Acme renamed</p>";
    await userEvent.click(screen.getByRole("button", { name: "Print" }));
    expect(await screen.findByTitle("Print preview")).toHaveAttribute("srcdoc", page);
    expect(to(asked, "/fmt-1/preview")).toHaveLength(2);
  });

  it("drops what the last print said when another format is chosen", async () => {
    printing({
      formats: [STANDARD, SHORT],
      job: () => ({ ...QUEUED, status: "failed", error: "template_error" }),
    });
    await print();
    await pass(1);
    expect(screen.getByRole("alert")).toHaveTextContent("does not fit this document");
    vi.useRealTimers();
    await userEvent.click(screen.getByRole("combobox", { name: "Format" }));
    await userEvent.click(await screen.findByRole("option", { name: "Short" }));
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getByRole("button", { name: "Download PDF" })).toBeInTheDocument();
  });

  it("offers no format to choose when there is one", async () => {
    printing();
    show(button);
    await userEvent.click(await screen.findByRole("button", { name: "Print" }));
    expect(screen.queryByRole("combobox")).toBeNull();
  });

  it("previews and prints with the chosen format, by keyboard alone", async () => {
    const user = userEvent.setup();
    const asked = printing({ formats: [STANDARD, SHORT] });
    show(button);
    await screen.findByRole("button", { name: "Print" });
    await user.tab();
    await user.keyboard("{Enter}");
    const choice = await screen.findByRole("combobox", { name: "Format" });
    expect(choice).toHaveTextContent("Standard");
    choice.focus();
    await user.keyboard("{Enter}");
    await user.click(await screen.findByRole("option", { name: "Short" }));
    await waitFor(() => expect(to(asked, "/fmt-2/preview")).toHaveLength(1));
    screen.getByRole("button", { name: "Download PDF" }).focus();
    await user.keyboard("{Enter}");
    await waitFor(() => expect(to(asked, "/fmt-2/render")).toHaveLength(1));
    expect(to(asked, "/fmt-1/render")).toHaveLength(0);
  });

  it("gives the focus back to the button when the dialog closes", async () => {
    printing();
    show(button);
    const opener = await screen.findByRole("button", { name: "Print" });
    await userEvent.click(opener);
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(opener).toHaveFocus();
  });

  it("follows the print and downloads the finished PDF", async () => {
    printing({ job: () => ({ ...QUEUED, status: "done", download_url: FILE }) });
    await print();
    await pass(1);
    expect(click).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("dialog")).toHaveTextContent("The file is ready.");
  });

  it("downloads the PDF although the dialog was closed", async () => {
    printing({ job: () => ({ ...QUEUED, status: "done", download_url: FILE }) });
    await print();
    await press("Close");
    expect(screen.getByRole("button", { name: "Printing…" })).toBeInTheDocument();
    await pass(1);
    expect(click).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("status")).toHaveTextContent("The file is ready.");
  });

  it("says why a print failed, in the person's language, and prints again", async () => {
    let job: unknown = { ...QUEUED, status: "failed", error: "expired" };
    const asked = printing({ job: () => job });
    await print("Nyomtatás", "PDF letöltése", "hu");
    await pass(1);
    expect(screen.getByRole("alert")).toHaveTextContent("A nyomtatás túl sokáig várakozott");
    expect(click).not.toHaveBeenCalled();
    job = { ...QUEUED, status: "done", download_url: FILE };
    await press("Próbálja újra");
    await pass(1);
    expect(to(asked, "/render")).toHaveLength(2);
    expect(click).toHaveBeenCalledTimes(1);
  });

  it("says on the button that a print failed after the dialog was closed", async () => {
    printing({ job: () => ({ ...QUEUED, status: "failed", error: "no_file" }) });
    await print();
    await press("Close");
    await pass(1);
    expect(screen.getByRole("status")).toHaveTextContent("could not be made or stored");
    await press("Print failed");
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
  });

  it("says when the finished file cannot be downloaded", async () => {
    printing({ job: () => ({ ...QUEUED, status: "done", download_url: null }) });
    await print();
    await pass(1);
    expect(screen.getByRole("dialog")).toHaveTextContent("it cannot be downloaded now");
    expect(click).not.toHaveBeenCalled();
  });

  it("shows what the API answers when the print is refused", async () => {
    printing({
      render: () => json({ title: "Forbidden", detail: "You may not print customers." }, 403),
    });
    await print();
    await pass(1);
    expect(screen.getByRole("alert")).toHaveTextContent("You may not print customers.");
  });

  it("says in the person's language that personal data is being anonymized", async () => {
    printing({
      render: () =>
        json(
          {
            title: "Conflict",
            detail: "Personal data is being anonymized. Try again shortly.",
            details: { reason: "anonymizing", retryable: true },
          },
          409,
        ),
    });
    await print("Nyomtatás", "PDF letöltése", "hu");
    await pass(1);
    expect(screen.getByRole("alert")).toHaveTextContent("anonimizálása folyamatban van");
  });

  it("cannot be pressed twice while it works, and keeps the focus", async () => {
    const asked = printing();
    show(button);
    await userEvent.click(await screen.findByRole("button", { name: "Print" }));
    const submit = screen.getByRole("button", { name: "Download PDF" });
    submit.focus();
    vi.useFakeTimers();
    await press("Download PDF");
    await pass(1);
    expect(submit).toHaveAttribute("aria-disabled", "true");
    expect(submit).toHaveFocus();
    await act(async () => {
      fireEvent.click(submit);
    });
    await pass(1);
    expect(to(asked, "/render")).toHaveLength(1);
  });

  it("never shows a reason it does not know", async () => {
    printing({ job: () => ({ ...QUEUED, status: "failed", error: "TemplateError: secret" }) });
    await print();
    await pass(1);
    expect(screen.getByRole("alert")).toHaveTextContent("could not be made or stored");
    expect(document.body).not.toHaveTextContent("secret");
  });

  it("stops asking after a while, says so, and can check the same print again", async () => {
    let answer: unknown = QUEUED;
    const asked = printing({ job: () => answer });
    await print();
    await pass(MAX_POLLS + 60);
    expect(to(asked, "/jobs/job-1")).toHaveLength(MAX_POLLS);
    expect(screen.getByRole("dialog")).toHaveTextContent("taking longer than usual");

    answer = { ...QUEUED, status: "done", download_url: FILE };
    await press("Check again");
    expect(click).toHaveBeenCalledTimes(1);
    expect(to(asked, "/jobs/job-1")).toHaveLength(MAX_POLLS + 1);
    expect(to(asked, "/render")).toHaveLength(1);
    expect(screen.queryByRole("button", { name: "Check again" })).toBeNull();
  });

  it("stops asking when the page is left", async () => {
    const asked = printing();
    await print();
    await pass(2);
    cleanup();
    const before = asked.length;
    await pass(10);
    expect(asked).toHaveLength(before);
  });
});

describe("PrintButton without PDF printing", () => {
  /** The frames given to the browser to print. */
  function printedFrames(): HTMLIFrameElement[] {
    return [...document.querySelectorAll<HTMLIFrameElement>("iframe[aria-hidden]")];
  }

  beforeEach(() => {
    features();
  });

  it("lets the browser print the page the server made", async () => {
    const asked = printing({ html: () => json({ html: "<h1>Acme for print</h1>" }) });
    show(button);
    await userEvent.click(await screen.findByRole("button", { name: "Print" }));
    expect(screen.getByRole("dialog")).toHaveTextContent("Your browser prints the page.");
    expect(screen.getByRole("dialog")).toHaveTextContent("changes you have not saved yet");
    await userEvent.click(screen.getByRole("button", { name: "Print in the browser" }));

    await waitFor(() => expect(printedFrames()).toHaveLength(1));
    const [frame] = printedFrames();
    expect(frame).toHaveAttribute("srcdoc", "<h1>Acme for print</h1>");
    expect(frame?.getAttribute("sandbox")).not.toContain("allow-scripts");
    const opened = vi.fn();
    const page = new EventTarget();
    Object.defineProperty(frame, "contentWindow", {
      value: Object.assign(page, { print: opened }),
    });
    await act(async () => {
      frame?.dispatchEvent(new Event("load"));
    });
    expect(opened).toHaveBeenCalledTimes(1);
    page.dispatchEvent(new Event("afterprint"));
    expect(printedFrames()).toHaveLength(0);
    expect(to(asked, "/render")).toHaveLength(0);
  });

  it("says why there is no page to print", async () => {
    printing({ html: () => json({ title: "Conflict", detail: "The format is disabled." }, 409) });
    show(button);
    await userEvent.click(await screen.findByRole("button", { name: "Print" }));
    await userEvent.click(screen.getByRole("button", { name: "Print in the browser" }));
    const dialog = within(screen.getByRole("dialog"));
    expect(await dialog.findByRole("alert")).toHaveTextContent("The format is disabled.");
    expect(dialog.getByRole("button", { name: "Try again" })).toBeInTheDocument();
    expect(printedFrames()).toHaveLength(0);
  });
});
