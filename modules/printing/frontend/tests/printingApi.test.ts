import { useSessionStore } from "@justerp/engine";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createPrintingClient, PrintingApiError, type PrintFormat } from "../src/printingApi.js";

const FORMAT: PrintFormat = {
  id: "fmt-1",
  name: "PRINTF-Std",
  entity: "crm.Customer",
  title: "Standard",
  template: "<h1>x</h1>",
  header_html: "",
  footer_html: "",
  header_first_page_html: "",
  footer_first_page_html: "",
  paper_size: "A4",
  orientation: "portrait",
  margin_top_mm: 15,
  margin_bottom_mm: 15,
  margin_left_mm: 15,
  margin_right_mm: 15,
  custom_width_mm: null,
  custom_height_mm: null,
  show_page_numbers: true,
  show_watermark: true,
  is_default: true,
  disabled: false,
  is_system: true,
  template_version: 2,
};

function ok(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

describe("printingApi", () => {
  beforeEach(() => {
    vi.unstubAllGlobals();
  });

  it("lists formats for an entity", async () => {
    const fetchImpl = vi.fn(async () => ok([FORMAT]));
    const client = createPrintingClient(fetchImpl, "token-1");
    const rows = await client.listFormats("crm.Customer");
    expect(rows).toEqual([FORMAT]);
    const [url, init] = fetchImpl.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toContain("/api/v1/m/printing/formats?entity=crm.Customer");
    expect((init.headers as Record<string, string>).authorization).toBe("Bearer token-1");
  });

  it("lists all formats without an entity filter", async () => {
    const fetchImpl = vi.fn(async () => ok([]));
    await createPrintingClient(fetchImpl).listFormats();
    const [url] = fetchImpl.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/v1/m/printing/formats?include_disabled=true");
  });

  it("updates a format with PATCH", async () => {
    const fetchImpl = vi.fn(async () => ok({ ...FORMAT, title: "New" }));
    const saved = await createPrintingClient(fetchImpl).updateFormat("fmt-1", {
      title: "New",
      disabled: true,
    });
    expect(saved.title).toBe("New");
    const [url, init] = fetchImpl.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/v1/m/printing/formats/fmt-1");
    expect(init.method).toBe("PATCH");
    // eslint-disable-next-line @typescript-eslint/no-base-to-string -- the value is a JSON scalar at runtime; String() is the intended conversion
    expect(JSON.parse(String(init.body))).toEqual({ title: "New", disabled: true });
  });

  it("previews and renders through the format endpoints", async () => {
    const fetchImpl = vi.fn(async () => ok({ html: "<p>x</p>" }));
    await createPrintingClient(fetchImpl).previewFormat("fmt-1", {
      entity: "crm.Customer",
      sample: true,
    });
    expect((fetchImpl.mock.calls[0] as unknown as [string])[0]).toBe(
      "/api/v1/m/printing/formats/fmt-1/preview",
    );
    const renderFetch = vi.fn(async () =>
      ok({ job_id: "job-1", status: "queued", download_url: null }),
    );
    await createPrintingClient(renderFetch).renderDocument("fmt-1", "crm.Customer", "doc-1");
    expect((renderFetch.mock.calls[0] as unknown as [string])[0]).toBe(
      "/api/v1/m/printing/formats/fmt-1/render",
    );
  });

  it("lists versions and restores one as new", async () => {
    const versionsFetch = vi.fn(async () =>
      ok([{ version: 1, title: "Standard", template: "<h1>x</h1>" }]),
    );
    const versions = await createPrintingClient(versionsFetch).listVersions("fmt-1");
    expect(versions).toHaveLength(1);
    expect((versionsFetch.mock.calls[0] as unknown as [string])[0]).toBe(
      "/api/v1/m/printing/formats/fmt-1/versions",
    );
    const restoreFetch = vi.fn(async () => ok({ ...FORMAT, template_version: 3 }));
    const restored = await createPrintingClient(restoreFetch).restoreVersion("fmt-1", 1);
    expect(restored.template_version).toBe(3);
  });

  it("queues lists and batches with progress", async () => {
    const listFetch = vi.fn(async () =>
      ok({ batch_id: "batch-1", status: "queued", total: 3, done: 0 }),
    );
    const listed = await createPrintingClient(listFetch).renderList({
      entity: "crm.Customer",
      limit: 100,
    });
    expect(listed.batch_id).toBe("batch-1");
    const batchFetch = vi.fn(async () =>
      ok({ batch_id: "batch-2", status: "queued", total: 2, done: 0 }),
    );
    const batched = await createPrintingClient(batchFetch).renderBatch({
      entity: "crm.Customer",
      document_ids: ["doc-1", "doc-2"],
      mode: "zip",
    });
    expect(batched.batch_id).toBe("batch-2");
    const [_, init] = batchFetch.mock.calls[0] as unknown as [string, RequestInit];
    // eslint-disable-next-line @typescript-eslint/no-base-to-string -- the value is a JSON scalar at runtime; String() is the intended conversion
    expect((JSON.parse(String(init.body)) as { mode: string }).mode).toBe("zip");
  });

  it("signs in as the person whose session it is", async () => {
    useSessionStore.setState({ accessToken: "token-1" });
    try {
      const fetchImpl = vi.fn(async () => ok([]));
      await createPrintingClient(fetchImpl).listFormats();
      const [, init] = fetchImpl.mock.calls[0] as unknown as [string, RequestInit];
      expect(init.headers).toMatchObject({ authorization: "Bearer token-1" });
    } finally {
      useSessionStore.setState({ accessToken: null });
    }
  });

  it("tells what is wrong, not only the kind of error", async () => {
    const problem = { title: "Conflict", detail: "another print format is titled 'Letter'" };
    const fetchImpl = vi.fn(async () => ok(problem, 409));
    await expect(createPrintingClient(fetchImpl).restoreVersion("fmt-1", 1)).rejects.toMatchObject({
      status: 409,
      message: problem.detail,
    });
  });

  it("maps HTTP errors to PrintingApiError with the status", async () => {
    const fetchImpl = vi.fn(async () => ok({ title: "forbidden" }, 403));
    const failed = createPrintingClient(fetchImpl).getFormat("fmt-1");
    await expect(failed).rejects.toMatchObject({ status: 403 });
    await expect(failed).rejects.toBeInstanceOf(PrintingApiError);
  });
});
