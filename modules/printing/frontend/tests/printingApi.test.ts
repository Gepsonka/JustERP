import { ApiError, useSessionStore } from "@justerp/engine";
import { afterEach, describe, expect, it, vi } from "vitest";
import { createPrintingClient, type PrintFormat } from "../src/printingApi.js";
import { API, json, mockApi } from "./helpers.js";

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

describe("printingApi", () => {
  const client = createPrintingClient();

  afterEach(() => {
    vi.unstubAllGlobals();
    useSessionStore.setState({ accessToken: null });
  });

  it.each([
    ["of an entity", "crm.Customer", `${API}/formats?entity=crm.Customer&include_disabled=true`],
    ["of all entities", undefined, `${API}/formats?include_disabled=true`],
  ])("lists the formats %s", async (_which, entity, url) => {
    const asked = mockApi(() => json([FORMAT]));
    expect(await client.listFormats(entity)).toEqual([FORMAT]);
    expect(asked[0]?.url).toBe(url);
  });

  it("updates a format with PATCH", async () => {
    const asked = mockApi(() => json({ ...FORMAT, title: "New" }));
    const saved = await client.updateFormat("fmt-1", { title: "New", disabled: true });
    expect(saved.title).toBe("New");
    expect(asked).toEqual([
      { method: "PATCH", url: `${API}/formats/fmt-1`, body: { title: "New", disabled: true } },
    ]);
  });

  it("previews and renders through the format endpoints", async () => {
    const asked = mockApi(() => json({}));
    await client.previewFormat("fmt-1", { entity: "crm.Customer", sample: true });
    await client.renderDocument("fmt-1", "crm.Customer", "doc-1");
    expect(asked).toEqual([
      {
        method: "POST",
        url: `${API}/formats/fmt-1/preview`,
        body: { entity: "crm.Customer", sample: true },
      },
      {
        method: "POST",
        url: `${API}/formats/fmt-1/render`,
        body: { entity: "crm.Customer", document_id: "doc-1" },
      },
    ]);
  });

  it("lists versions and restores one as new", async () => {
    const asked = mockApi((url) =>
      url.endsWith("/versions")
        ? json([{ version: 1, title: "Standard", template: "<h1>x</h1>" }])
        : json({ ...FORMAT, template_version: 3 }),
    );
    expect(await client.listVersions("fmt-1")).toHaveLength(1);
    expect((await client.restoreVersion("fmt-1", 1)).template_version).toBe(3);
    expect(asked.map(({ url }) => url)).toEqual([
      `${API}/formats/fmt-1/versions`,
      `${API}/formats/fmt-1/restore`,
    ]);
  });

  it("queues lists and batches with progress", async () => {
    const asked = mockApi((url) =>
      json({ batch_id: url.includes("/lists/") ? "batch-1" : "batch-2", status: "queued" }),
    );
    const listed = await client.renderList({ entity: "crm.Customer", limit: 100 });
    const batched = await client.renderBatch({
      entity: "crm.Customer",
      document_ids: ["doc-1", "doc-2"],
      mode: "zip",
    });
    expect([listed.batch_id, batched.batch_id]).toEqual(["batch-1", "batch-2"]);
    expect(asked[1]?.body).toMatchObject({ mode: "zip" });
  });

  it("signs in as the person whose session it is", async () => {
    useSessionStore.setState({ accessToken: "token-1" });
    mockApi(() => json([]));
    await client.listFormats();
    const [, init] = vi.mocked(fetch).mock.calls[0] ?? [];
    expect(new Headers(init?.headers).get("authorization")).toBe("Bearer token-1");
  });

  it("tells what is wrong, not only the kind of error", async () => {
    const problem = { title: "Conflict", detail: "another print format is titled 'Letter'" };
    mockApi(() => json(problem, 409));
    await expect(client.restoreVersion("fmt-1", 1)).rejects.toMatchObject({
      status: 409,
      message: problem.detail,
    });
  });

  it("maps HTTP errors to ApiError with the status", async () => {
    mockApi(() => json({ title: "forbidden" }, 403));
    const failed = client.getFormat("fmt-1");
    await expect(failed).rejects.toMatchObject({ status: 403 });
    await expect(failed).rejects.toBeInstanceOf(ApiError);
  });
});
