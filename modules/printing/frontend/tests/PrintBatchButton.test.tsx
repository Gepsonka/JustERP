import { act, cleanup, fireEvent, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { PrintBatchButton } from "../src/PrintBatchButton.js";
import { MAX_POLLS } from "../src/usePrint.js";
import { json, mockApi, pass, renderButton } from "./helpers.js";

const BATCH_URL = "/api/v1/m/printing/batches/batch-1";
const QUEUED = {
  batch_id: "batch-1",
  status: "queued",
  total: 2,
  done: 0,
  error: null,
  download_url: null,
};

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

/** Press the button; the batch answers `batch()`. */
async function pressWith(batch: () => unknown): Promise<string[]> {
  const asked = mockApi((url) => {
    if (url === "/api/v1/m/printing/batches/render") return json(QUEUED, 202);
    if (url === BATCH_URL) return json(batch());
    return json({ title: "not found" }, 404);
  });
  const button = await renderButton(
    <PrintBatchButton entity="crm.Customer" documentIds={["a", "b"]} mode="zip" />,
    "Batch print crm.Customer",
  );
  vi.useFakeTimers();
  await act(async () => {
    fireEvent.click(button);
  });
  return asked;
}

describe("PrintBatchButton", () => {
  it("queues a batch, polls progress, and downloads the file", async () => {
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    let answer: unknown = { ...QUEUED, status: "rendering", done: 1 };
    await pressWith(() => answer);
    await pass(1);
    expect(screen.getByRole("button")).toHaveTextContent("Printing… (1/2)");
    answer = { ...QUEUED, status: "done", done: 2, download_url: "https://files.example/b.zip" };
    await pass(1);
    expect(click).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("status")).toHaveTextContent("The file is ready.");
  });

  it("stops asking after a while and says so", async () => {
    const asked = await pressWith(() => QUEUED);
    await pass(MAX_POLLS + 60);
    expect(asked.filter((url) => url === BATCH_URL)).toHaveLength(MAX_POLLS);
    expect(screen.getByRole("status")).toHaveTextContent("taking longer than usual");
  });
});
