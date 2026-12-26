import { act, cleanup, fireEvent, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from "vitest";
import { PrintButton } from "../src/PrintButton.js";
import { MAX_POLLS } from "../src/usePrint.js";
import { json, mockApi, pass, renderButton } from "./helpers.js";

const FORMAT = {
  id: "fmt-1",
  entity: "crm.Customer",
  title: "Standard",
  is_default: true,
  disabled: false,
};
const JOB_URL = "/api/v1/m/printing/jobs/job-1";
const QUEUED = { job_id: "job-1", status: "queued", error: null, download_url: null };

let click: MockInstance<() => void>;

beforeEach(() => {
  click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  click.mockRestore();
});

/** The API with one format, whose job answers `job()`. */
function printingWith(job: () => unknown): string[] {
  return mockApi((url) => {
    if (url.startsWith("/api/v1/m/printing/formats?")) return json([FORMAT]);
    if (url === "/api/v1/m/printing/formats/fmt-1/render") return json(QUEUED, 202);
    if (url === JOB_URL) return json(job());
    return json({ title: "not found" }, 404);
  });
}

async function press(language = "en", name = "Print crm.Customer"): Promise<void> {
  const button = await renderButton(
    <PrintButton entity="crm.Customer" documentId="doc-1" />,
    name,
    language,
  );
  vi.useFakeTimers();
  await act(async () => {
    fireEvent.click(button);
  });
}

describe("PrintButton", () => {
  it("renders, polls the job and downloads the finished PDF", async () => {
    printingWith(() => ({ ...QUEUED, status: "done", download_url: "https://files.example/1" }));
    await press();
    await pass(1);
    expect(click).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("status")).toHaveTextContent("The file is ready.");
  });

  it("says why a print failed, in the person's language", async () => {
    printingWith(() => ({ ...QUEUED, status: "failed", error: "expired" }));
    await press("hu", "Nyomtatás: crm.Customer");
    await pass(1);
    expect(screen.getByRole("alert")).toHaveTextContent("A nyomtatás túl sokáig várakozott");
    expect(click).not.toHaveBeenCalled();
  });

  it("never shows a reason it does not know", async () => {
    printingWith(() => ({ ...QUEUED, status: "failed", error: "TemplateError: secret" }));
    await press();
    await pass(1);
    expect(screen.getByRole("alert")).toHaveTextContent("could not be made or stored");
    expect(document.body).not.toHaveTextContent("secret");
  });

  it("stops asking after a while, says so, and can check the same print again", async () => {
    let answer: unknown = QUEUED;
    const asked = printingWith(() => answer);
    const polls = (): number => asked.filter((url) => url === JOB_URL).length;
    await press();
    await pass(MAX_POLLS + 60);
    expect(polls()).toBe(MAX_POLLS);
    expect(screen.getByRole("status")).toHaveTextContent("taking longer than usual");

    answer = { ...QUEUED, status: "done", download_url: "https://files.example/1" };
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Check again" }));
    });
    expect(click).toHaveBeenCalledTimes(1);
    expect(polls()).toBe(MAX_POLLS + 1);
    expect(asked.filter((url) => url.endsWith("/render"))).toHaveLength(1);
    expect(screen.queryByRole("button", { name: "Check again" })).toBeNull();
  });

  it("stops asking when the page is left", async () => {
    const asked = printingWith(() => QUEUED);
    await press();
    await pass(2);
    cleanup();
    const before = asked.length;
    await pass(10);
    expect(asked).toHaveLength(before);
  });
});
