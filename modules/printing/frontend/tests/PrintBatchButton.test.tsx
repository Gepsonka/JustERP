import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { PrintBatchButton } from "../src/PrintBatchButton.js";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("PrintBatchButton", () => {
  it("queues a batch, polls progress, and downloads the file", async () => {
    const urls: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        urls.push(url);
        const json = (body: unknown, status = 200) =>
          new Response(JSON.stringify(body), {
            status,
            headers: { "content-type": "application/json" },
          });
        if (url === "/api/v1/m/printing/batches/render")
          return json({ batch_id: "batch-1", status: "queued", total: 2, done: 0 }, 202);
        if (url === "/api/v1/m/printing/batches/batch-1")
          return json({
            batch_id: "batch-1",
            status: "done",
            total: 2,
            done: 2,
            download_url: "https://files.example/batch.zip",
            result_mime: "application/zip",
          });
        return json({ title: "not found" }, 404);
      }),
    );
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    try {
      const user = userEvent.setup();
      render(<PrintBatchButton entity="crm.Customer" documentIds={["a", "b"]} mode="zip" />);
      await user.click(screen.getByRole("button", { name: /Batch print/ }));
      await waitFor(() => expect(click).toHaveBeenCalled(), { timeout: 8000 });
      expect(urls).toContain("/api/v1/m/printing/batches/render");
      expect(await screen.findByRole("status")).toHaveTextContent(/Ready/);
    } finally {
      click.mockRestore();
    }
  });
});
