import { ApiError } from "@justerp/engine";
import { afterEach, describe, expect, it, vi } from "vitest";
import { createComplianceClient } from "../src/complianceApi.js";
import { mockApi } from "./server.js";

describe("complianceApi", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("stages and runs a full export", async () => {
    const bodies: unknown[] = [];
    mockApi((url, init) => {
      bodies.push(init?.body);
      if (url === "/api/v1/m/compliance/exports") return { id: "job-1", status: "queued" };
      if (url === "/api/v1/m/compliance/exports/job-1/run") {
        return { id: "job-1", status: "done", file_sha256: "abc" };
      }
      return 404;
    });
    const client = createComplianceClient();
    const created = await client.createExport({ kind: "full", one_time_use: true });
    expect(created.id).toBe("job-1");
    expect(bodies[0]).toContain('"one_time_use":true');
    const ran = await client.runExport("job-1");
    expect(ran.status).toBe("done");
  });

  it("previews then executes an anonymization with the typed confirmation", async () => {
    mockApi((url, init) => {
      if (url === "/api/v1/m/compliance/anonymizations/preview") {
        return { id: "run-1", status: "preview", confirmation: "ANONYMIZE 1 ROW" };
      }
      if (url === "/api/v1/m/compliance/anonymizations/execute") {
        expect(init?.body).toContain("ANONYMIZE 1 ROW");
        return { id: "run-1", status: "done" };
      }
      return 404;
    });
    const client = createComplianceClient();
    const preview = await client.previewAnonymization({
      kind: "document",
      entity: "crm.Contact",
      document_id: "doc-1",
    });
    expect(preview.confirmation).toBe("ANONYMIZE 1 ROW");
    const done = await client.executeAnonymization(preview.id, preview.confirmation ?? "", {
      kind: "document",
      entity: "crm.Contact",
      document_id: "doc-1",
    });
    expect(done.status).toBe("done");
  });

  it("downloads fetch the short-lived link and raise typed errors", async () => {
    mockApi((url) => {
      if (url === "/api/v1/m/compliance/exports/job-1/download") {
        return { url: "https://files.example/x.zip", expires_in: 900 };
      }
      return Response.json({ title: "Gone", detail: "The file has expired" }, { status: 410 });
    });
    const client = createComplianceClient();
    const link = await client.downloadExport("job-1");
    expect(link.kind).toBe("link");
    if (link.kind === "link") expect(link.url).toContain("https://files.example/");
    await expect(client.downloadExport("job-2")).rejects.toMatchObject({
      status: 410,
      message: "The file has expired",
    });
    try {
      await client.downloadExport("job-2");
      expect.unreachable();
    } catch (error) {
      expect(error).toBeInstanceOf(ApiError);
    }
  });

  it("downloads return the file itself for subject jobs", async () => {
    const bytes = new TextEncoder().encode('{"format":"justerp-subject-export"}');
    mockApi(
      () =>
        new Response(bytes, {
          headers: {
            "content-type": "application/json",
            "content-disposition": 'attachment; filename="subject-x.json"',
          },
        }),
    );
    const client = createComplianceClient();
    const file = await client.downloadExport("job-9");
    expect(file.kind).toBe("file");
    if (file.kind === "file") {
      expect(file.filename).toBe("subject-x.json");
      expect(await file.blob.text()).toContain("justerp-subject-export");
    }
  });

  it("lists runs and reads the audit log", async () => {
    mockApi((url) => {
      if (url === "/api/v1/m/compliance/anonymizations") return [{ id: "run-1" }];
      if (url === "/api/v1/m/compliance/anonymizations/log/entries") return [];
      return 404;
    });
    const client = createComplianceClient();
    expect(await client.listRuns()).toEqual([{ id: "run-1" }]);
    expect(await client.listLog()).toEqual([]);
  });
});
