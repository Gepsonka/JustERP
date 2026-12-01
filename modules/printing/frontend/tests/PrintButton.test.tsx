import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { PrintButton } from "../src/PrintButton.js";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function installFetch(scenario: "ok" | "failed"): void {
  const json = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), {
      status,
      headers: { "content-type": "application/json" },
    });
  const format = {
    id: "fmt-1",
    entity: "crm.Customer",
    title: "Standard",
    is_default: true,
    disabled: false,
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, _init?: RequestInit) => {
      if (url.startsWith("/api/v1/m/printing/formats?")) return json([format]);
      if (url === "/api/v1/m/printing/formats/fmt-1/render") {
        return json({ job_id: "job-1", status: "queued" }, 202);
      }
      if (url === "/api/v1/m/printing/jobs/job-1") {
        if (scenario === "failed") {
          return json({ job_id: "job-1", status: "failed", error: "boom" });
        }
        return json({
          job_id: "job-1",
          status: "done",
          download_url: "https://files.example/job-1.pdf",
        });
      }
      return json({ title: "not found" }, 404);
    }),
  );
}

describe("PrintButton", () => {
  it("renders, polls the job and downloads the finished PDF", async () => {
    installFetch("ok");
    const user = userEvent.setup();
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    try {
      render(
        <MemoryRouter>
          <PrintButton entity="crm.Customer" documentId="doc-1" />
        </MemoryRouter>,
      );
      await user.click(await screen.findByRole("button", { name: "Print crm.Customer" }));
      await waitFor(() => expect(click).toHaveBeenCalled(), { timeout: 5000 });
    } finally {
      click.mockRestore();
    }
  });

  it("names the cause when the job fails", async () => {
    installFetch("failed");
    const user = userEvent.setup();
    render(
      <MemoryRouter>
        <PrintButton entity="crm.Customer" documentId="doc-1" />
      </MemoryRouter>,
    );
    await user.click(await screen.findByRole("button", { name: "Print crm.Customer" }));
    // The component polls the job on a timer: allow for a slow machine like the sibling test does.
    expect(await screen.findByRole("alert", {}, { timeout: 5000 })).toHaveTextContent("boom");
  });
});
