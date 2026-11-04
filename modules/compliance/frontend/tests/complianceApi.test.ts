import { beforeEach, describe, expect, it, vi } from "vitest";
import { ComplianceApiError, createComplianceClient } from "../src/complianceApi.js";

function ok(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

describe("complianceApi", () => {
  beforeEach(() => {
    vi.unstubAllGlobals();
  });

  it("stages and runs a full export", async () => {
    const fetchImpl = vi.fn(async (url: string) => {
      if (url === "/api/v1/m/compliance/exports") return ok({ id: "job-1", status: "queued" });
      if (url === "/api/v1/m/compliance/exports/job-1/run") {
        return ok({ id: "job-1", status: "done", file_sha256: "abc" });
      }
      return ok({}, 404);
    });
    const client = createComplianceClient(fetchImpl, "token-1");
    const created = await client.createExport({ kind: "full", one_time_use: true });
    expect(created.id).toBe("job-1");
    const [url, init] = fetchImpl.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/v1/m/compliance/exports");
    expect((init.headers as Record<string, string>).authorization).toBe("Bearer token-1");
    expect(init.body).toContain('"one_time_use":true');
    const ran = await client.runExport("job-1");
    expect(ran.status).toBe("done");
  });

  it("previews then executes an anonymization with the typed confirmation", async () => {
    const fetchImpl = vi.fn(async (url: string, init?: RequestInit) => {
      if (url === "/api/v1/m/compliance/anonymizations/preview") {
        return ok({ id: "run-1", status: "preview", confirmation: "ANONYMIZE 1 ROW" });
      }
      if (url === "/api/v1/m/compliance/anonymizations/execute") {
        expect(init?.body).toContain("ANONYMIZE 1 ROW");
        return ok({ id: "run-1", status: "done" });
      }
      return ok({}, 404);
    });
    const client = createComplianceClient(fetchImpl);
    const preview = await client.previewAnonymization({
      kind: "document",
      entity: "crm.Contact",
      document_id: "doc-1",
    });
    expect(preview.confirmation).toBe("ANONYMIZE 1 ROW");
    const done = await client.executeAnonymization(preview.id, preview.confirmation ?? "");
    expect(done.status).toBe("done");
  });

  it("downloads fetch the short-lived link and raise typed errors", async () => {
    const fetchImpl = vi.fn(async (url: string) => {
      if (url === "/api/v1/m/compliance/exports/job-1/download") {
        return ok({ url: "https://files.example/x.zip", expires_in: 900 });
      }
      return ok({ title: "gone" }, 410);
    });
    const client = createComplianceClient(fetchImpl);
    const link = await client.downloadExport("job-1");
    expect(link.kind).toBe("link");
    if (link.kind === "link") expect(link.url).toContain("https://files.example/");
    await expect(client.downloadExport("job-2")).rejects.toMatchObject({ status: 410 });
    try {
      await client.downloadExport("job-2");
      expect.unreachable();
    } catch (error) {
      expect(error).toBeInstanceOf(ComplianceApiError);
    }
  });

  it("downloads return the file itself for subject jobs", async () => {
    const bytes = new TextEncoder().encode('{"format":"justerp-subject-export"}');
    const fetchImpl = vi.fn(
      async () =>
        new Response(bytes, {
          status: 200,
          headers: {
            "content-type": "application/json",
            "content-disposition": 'attachment; filename="subject-x.json"',
          },
        }),
    );
    const client = createComplianceClient(fetchImpl);
    const file = await client.downloadExport("job-9");
    expect(file.kind).toBe("file");
    if (file.kind === "file") {
      expect(file.filename).toBe("subject-x.json");
      expect(await file.blob.text()).toContain("justerp-subject-export");
    }
  });

  it("lists runs and reads the audit log", async () => {
    const fetchImpl = vi.fn(async (url: string) => {
      if (url === "/api/v1/m/compliance/anonymizations") return ok([{ id: "run-1" }]);
      if (url === "/api/v1/m/compliance/anonymizations/log/entries") return ok([]);
      return ok({}, 404);
    });
    const client = createComplianceClient(fetchImpl);
    expect(await client.listRuns()).toEqual([{ id: "run-1" }]);
    expect(await client.listLog()).toEqual([]);
  });
});
