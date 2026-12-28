import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, createApiClient } from "../src/api-client.js";
import { setTimeZone } from "../src/moments.js";
import { isRetryableConflict } from "../src/repeat-safe.js";

function jsonResponse(body: unknown, init?: { status?: number; etag?: string }): Response {
  const headers = new Headers();
  if (init?.etag !== undefined) headers.set("ETag", init.etag);
  return new Response(body === null ? "" : JSON.stringify(body), {
    status: init?.status ?? 200,
    headers,
  });
}

/** A 204 as the API sends it: FastAPI names JSON as its type, though it has no body. */
const noContent = (): Response =>
  new Response(null, { status: 204, headers: { "content-type": "application/json" } });

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("two writes at the same moment", () => {
  const collision = (): Response =>
    jsonResponse({ title: "conflict", details: { retryable: true } }, { status: 409 });

  function answers(...responses: Response[]): RequestInit[] {
    const sent: RequestInit[] = [];
    vi.stubGlobal("fetch", (_url: string, init: RequestInit) => {
      sent.push(init);
      return Promise.resolve(responses[sent.length - 1]);
    });
    return sent;
  }
  const api = createApiClient({ baseUrl: "", getToken: () => "token" });

  it("sends the one that was undone again by itself, once and unchanged", async () => {
    const sent = answers(collision(), jsonResponse({ id: "1", version: 2 }));
    expect(await api.updateDocument("crm.Customer", "1", { version: 1 })).toMatchObject({
      version: 2,
    });
    expect(sent).toHaveLength(2);
    expect(sent[1]).toEqual(sent[0]);
  });

  it("gives up after that", async () => {
    const sent = answers(collision(), collision(), jsonResponse({ id: "1" }));
    const refused = await api
      .updateDocument("crm.Customer", "1", { version: 1 })
      .catch((caught: unknown) => caught);
    expect(isRetryableConflict(refused)).toBe(true);
    expect(sent).toHaveLength(2);
  });

  it("does not repeat a write that somebody else's change stands against", async () => {
    const sent = answers(jsonResponse({ title: "changed" }, { status: 409 }));
    const refused = await api
      .updateDocument("crm.Customer", "1", { version: 1 })
      .catch((caught: unknown) => caught);
    expect(isRetryableConflict(refused)).toBe(false);
    expect(sent).toHaveLength(1);
  });
});

describe("a key for what is created once", () => {
  it("goes with new records, comments and transitions", async () => {
    const sent: (string | null)[] = [];
    vi.stubGlobal("fetch", (_url: string, init: RequestInit) => {
      sent.push(new Headers(init.headers).get("Idempotency-Key"));
      return Promise.resolve(jsonResponse({ id: "1" }));
    });
    const api = createApiClient({ baseUrl: "", getToken: () => "token" });
    await api.createDocument("crm.Customer", {}, { idempotencyKey: "a" });
    await api.createComment("crm.Customer", "1", { body: "x" }, { idempotencyKey: "b" });
    await api.runTransition("crm.Customer", "1", "submit", { version: 1 }, { idempotencyKey: "c" });
    await api.createDocument("crm.Customer", {});
    expect(sent).toEqual(["a", "b", "c", null]);
  });
});

describe("createApiClient", () => {
  it("attaches the bearer token and parses the document", async () => {
    const fetchMock = vi.fn(async () => jsonResponse({ id: "1", customer_name: "Acme" }));
    vi.stubGlobal("fetch", fetchMock);
    const api = createApiClient({ baseUrl: "", getToken: () => "token-123" });

    const doc = await api.getDocument("crm.Customer", "1");

    expect(doc).toEqual({ id: "1", customer_name: "Acme" });
    const [, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect((init.headers as Record<string, string>).authorization).toBe("Bearer token-123");
  });

  it("sends the shell language as Accept-Language (issue #64)", async () => {
    const fetchMock = vi.fn(async () => jsonResponse({ languages: [], current: "hu" }));
    vi.stubGlobal("fetch", fetchMock);
    const api = createApiClient({
      baseUrl: "",
      getToken: () => "token",
      getLanguage: () => "hu",
    });

    await api.getLanguages();

    const [, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect((init.headers as Record<string, string>)["accept-language"]).toBe("hu");
  });

  it("says in which time zone the device is, whatever the person has set", async () => {
    vi.stubEnv("TZ", "Australia/Adelaide");
    setTimeZone("Europe/Budapest");
    try {
      const fetchMock = vi.fn(async () => jsonResponse({ languages: [], current: "hu" }));
      vi.stubGlobal("fetch", fetchMock);
      await createApiClient({ baseUrl: "", getToken: () => "token" }).getLanguages();
      const [, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
      expect((init.headers as Record<string, string>)["time-zone"]).toBe("Australia/Adelaide");
    } finally {
      setTimeZone(null);
      vi.unstubAllEnvs();
    }
  });

  it("omits Accept-Language when the shell has no language yet", async () => {
    const fetchMock = vi.fn(async () => jsonResponse({ languages: [], current: "en" }));
    vi.stubGlobal("fetch", fetchMock);
    const api = createApiClient({ baseUrl: "", getToken: () => null, getLanguage: () => null });

    await api.getLanguages();

    const [, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect((init.headers as Record<string, string>)["accept-language"]).toBeUndefined();
  });

  it("throws a 400 ApiError with field errors", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        jsonResponse(
          { errors: [{ field: "customer_name", message: "is required" }] },
          { status: 400 },
        ),
      ),
    );
    const api = createApiClient({ baseUrl: "", getToken: () => "token" });

    const error = await api.createDocument("crm.Customer", {}).then(
      () => null,
      (caught: unknown) => caught,
    );
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBe(400);
    expect((error as ApiError).fieldErrors).toEqual([
      { field: "customer_name", message: "is required" },
    ]);
  });

  it("keeps the field errors of a 422, such as a required field that was emptied", async () => {
    const errors = [{ field: "currency", message: "must not be empty", code: "required" }];
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        jsonResponse({ title: "Unprocessable", detail: "No.", errors }, { status: 422 }),
      ),
    );
    const api = createApiClient({ baseUrl: "", getToken: () => "token" });

    const error = await api
      .updateDocument("crm.Customer", "c-1", { version: 1, currency: null })
      .then(
        () => null,
        (caught: unknown) => caught,
      );
    expect(error).toMatchObject({ status: 422, detail: "No." });
    expect((error as ApiError).fieldErrors).toMatchObject([{ field: "currency" }]);
  });

  it("throws a 409 ApiError with the current version", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        jsonResponse(
          { title: "modified concurrently", details: { current_version: 4 } },
          { status: 409 },
        ),
      ),
    );
    const api = createApiClient({ baseUrl: "", getToken: () => "token" });

    const error = await api.updateDocument("crm.Customer", "1", { version: 3 }).then(
      () => null,
      (caught: unknown) => caught,
    );
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBe(409);
    expect((error as ApiError).fieldErrors).toEqual([]);
    expect((error as ApiError).details?.current_version).toBe(4);
  });

  it("throws a 409 ApiError with field errors for a duplicate", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        jsonResponse(
          {
            title: "Duplicate crm.Customer: email already exists",
            errors: [{ field: "email", code: "duplicate", message: "already exists" }],
            details: { constraint: "uq_customer_tenant_id_email", field: "email" },
          },
          { status: 409 },
        ),
      ),
    );
    const api = createApiClient({ baseUrl: "", getToken: () => "token" });

    const error = await api.createDocument("crm.Customer", {}).then(
      () => null,
      (caught: unknown) => caught,
    );
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBe(409);
    expect((error as ApiError).fieldErrors).toEqual([
      { field: "email", message: "already exists" },
    ]);
    expect((error as ApiError).details?.field).toBe("email");
    expect((error as ApiError).message).toBe("email: already exists");
  });

  it("lists the tenant memberships", async () => {
    const fetchMock = vi.fn(async () =>
      jsonResponse([
        { id: "t1", name: "Acme", slug: "acme", current: true },
        { id: "t2", name: "Globex", slug: "globex", current: false },
      ]),
    );
    vi.stubGlobal("fetch", fetchMock);
    const api = createApiClient({ baseUrl: "", getToken: () => "token" });

    await expect(api.listTenants()).resolves.toEqual([
      { id: "t1", name: "Acme", slug: "acme", current: true },
      { id: "t2", name: "Globex", slug: "globex", current: false },
    ]);
    const [url] = fetchMock.mock.calls[0] as unknown as [string];
    expect(url).toBe("/api/v1/session/tenants");
  });

  it("surfaces the server title on 403", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        jsonResponse(
          { type: "forbidden", title: "crm.Customer: 'delete' not allowed for role viewer" },
          { status: 403 },
        ),
      ),
    );
    const api = createApiClient({ baseUrl: "", getToken: () => "token" });

    const error = await api.listDocuments("crm.Customer").then(
      () => null,
      (caught: unknown) => caught,
    );
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBe(403);
    expect((error as ApiError).isForbidden()).toBe(true);
    expect((error as ApiError).message).toBe("crm.Customer: 'delete' not allowed for role viewer");
  });

  it.each([403, 404])("keeps what a %i says besides its text", async (status) => {
    const details = { went_through: true };
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonResponse({ title: "Refused", detail: "Done.", details }, { status })),
    );
    const client = createApiClient({ baseUrl: "http://test", getToken: () => "t" });
    await expect(client.listDocuments("t.order")).rejects.toMatchObject({
      status,
      detail: "Done.",
      details,
    });
  });

  it("surfaces the server title on 403 metadata fetch", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        jsonResponse(
          { type: "forbidden", title: "crm.Customer: 'read' not allowed for role viewer" },
          { status: 403 },
        ),
      ),
    );
    const api = createApiClient({ baseUrl: "", getToken: () => "token" });

    const error = await api.getMeta("crm.Customer").then(
      () => null,
      (caught: unknown) => caught,
    );
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBe(403);
    expect((error as ApiError).message).toContain("crm.Customer");
  });

  it("notifies on 401 so the shell can sign out", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response("", { status: 401 })),
    );
    const onUnauthorized = vi.fn();
    const api = createApiClient({ baseUrl: "", getToken: () => "token", onUnauthorized });

    await expect(api.listDocuments("crm.Customer")).rejects.toBeInstanceOf(ApiError);
    expect(onUnauthorized).toHaveBeenCalledTimes(1);
  });

  it("keeps auxiliary boot reads silent on 401 when asked, so they degrade", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response("", { status: 401 })),
    );
    const onUnauthorized = vi.fn();
    const api = createApiClient({ baseUrl: "", getToken: () => "token", onUnauthorized });

    await expect(api.getTheme({ silentUnauthorized: true })).rejects.toMatchObject({
      status: 401,
    });
    await expect(
      api.getCompanyTheme("company-1", { silentUnauthorized: true }),
    ).rejects.toMatchObject({ status: 401 });
    await expect(api.getBranding({ silentUnauthorized: true })).rejects.toMatchObject({
      status: 401,
    });
    await expect(
      api.getCompanyBranding("company-1", { silentUnauthorized: true }),
    ).rejects.toMatchObject({ status: 401 });
    expect(onUnauthorized).not.toHaveBeenCalled();
  });

  it("keeps theme and branding loud by default so a dead token signs out", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response("", { status: 401 })),
    );
    const onUnauthorized = vi.fn();
    const api = createApiClient({ baseUrl: "", getToken: () => "token", onUnauthorized });

    await expect(api.getTheme()).rejects.toMatchObject({ status: 401 });
    await expect(api.getCompanyTheme("company-1")).rejects.toMatchObject({ status: 401 });
    await expect(api.getBranding()).rejects.toMatchObject({ status: 401 });
    await expect(api.getCompanyBranding("company-1")).rejects.toMatchObject({ status: 401 });
    expect(onUnauthorized).toHaveBeenCalledTimes(4);
  });

  it("returns the cached copy on 304", async () => {
    const notModified = { status: 304, headers: new Headers() } as Response;
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => notModified),
    );
    const api = createApiClient({ baseUrl: "", getToken: () => "token" });

    const result = await api.getMeta("crm.Customer", { etag: '"1:abc"' });

    expect(result.notModified).toBe(true);
    expect(result.etag).toBe('"1:abc"');
  });

  it("fetches shell navigation from /meta/navigation", async () => {
    const fetchMock = vi.fn(async () =>
      jsonResponse({
        navigation: [{ section: "Sales", label: "Customers", path: "/app/crm.Customer" }],
        enabled_modules: ["crm"],
      }),
    );
    vi.stubGlobal("fetch", fetchMock);
    const api = createApiClient({ baseUrl: "", getToken: () => "token" });

    const response = await api.getNavigation();

    expect(response.navigation).toHaveLength(1);
    expect(response.enabled_modules).toEqual(["crm"]);
    const [url] = fetchMock.mock.calls[0] as unknown as [string];
    expect(url).toBe("/api/v1/meta/navigation");
  });

  it("surfaces 404 navigation so the shell can fall back to the registry", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonResponse({ title: "not found" }, { status: 404 })),
    );
    const api = createApiClient({ baseUrl: "", getToken: () => "token" });

    const error = await api.getNavigation().then(
      () => null,
      (caught: unknown) => caught,
    );
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).isNotFound()).toBe(true);
  });

  it("returns no runtime modules on a 404 (older backend)", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonResponse({ title: "not found" }, { status: 404 })),
    );
    const api = createApiClient({ baseUrl: "", getToken: () => "token" });

    await expect(api.getFrontendModules()).resolves.toEqual({
      modules: [],
      signing: { required: false, key_id: null, public_key: null },
    });
  });

  it("returns no runtime modules on an invalid shape instead of breaking", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonResponse({ modules: [{ module: "xrt" }] })),
    );
    const api = createApiClient({ baseUrl: "", getToken: () => "token" });

    await expect(api.getFrontendModules()).resolves.toEqual({
      modules: [],
      signing: { required: false, key_id: null, public_key: null },
    });
  });

  it("parses the enabled runtime modules with their trust config", async () => {
    const fetchMock = vi.fn(async () =>
      jsonResponse({
        modules: [
          {
            module: "xrt",
            version: "0.1.0",
            entry: "/api/v1/frontend-modules/xrt/0.1.0/index.js",
            integrity: "sha384-AAAA",
            shared: { react: "19.0.0" },
            depends: [],
            signature: null,
            files: [],
          },
        ],
        signing: { required: true, key_id: "2026-11", public_key: null },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);
    const api = createApiClient({ baseUrl: "", getToken: () => "token" });

    const response = await api.getFrontendModules();

    expect(response.modules).toHaveLength(1);
    expect(response.modules[0]?.entry).toBe("/api/v1/frontend-modules/xrt/0.1.0/index.js");
    expect(response.signing.required).toBe(true);
    const [url] = fetchMock.mock.calls[0] as unknown as [string];
    expect(url).toBe("/api/v1/meta/frontend-modules");
  });

  it("rejects an invalid navigation shape instead of rendering empty", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonResponse({ navigation: [{ label: "No section" }] })),
    );
    const api = createApiClient({ baseUrl: "", getToken: () => "token" });

    await expect(api.getNavigation()).rejects.toThrow(/Invalid navigation response/);
  });

  it("posts the tenant switch with no body back", async () => {
    const fetchMock = vi.fn(async () => noContent());
    vi.stubGlobal("fetch", fetchMock);
    const api = createApiClient({ baseUrl: "", getToken: () => "token" });

    await api.switchTenant("tenant-2");

    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/v1/session/switch-tenant");
    expect(init.method).toBe("POST");
    expect(init.body).toBe(JSON.stringify({ tenant_id: "tenant-2" }));
  });

  it("sends list params and returns the cursor page", async () => {
    const fetchMock = vi.fn(async () =>
      jsonResponse({ items: [{ id: "1" }], next_cursor: "cursor-2" }),
    );
    vi.stubGlobal("fetch", fetchMock);
    const api = createApiClient({ baseUrl: "", getToken: () => "token" });

    const page = await api.listDocuments("crm.Customer", {
      filters: { field: "status", op: "=", value: "Active" },
      order_by: "-modified_at",
      limit: 20,
    });

    expect(page.next_cursor).toBe("cursor-2");
    const [url] = fetchMock.mock.calls[0] as unknown as [string];
    expect(url).toContain("/api/v1/resource/crm.Customer?");
    expect(url).toContain("order_by=-modified_at");
    expect(url).toContain("filters=");
  });

  it("queries the link search endpoint with the query and limit", async () => {
    const fetchMock = vi.fn(async () =>
      jsonResponse({ items: [{ id: "c1", name: "CUST-00001", customer_name: "Acme" }] }),
    );
    vi.stubGlobal("fetch", fetchMock);
    const api = createApiClient({ baseUrl: "", getToken: () => "token" });

    const result = await api.searchLinks("crm.Customer", "acme", { limit: 10 });

    expect(result.items).toEqual([{ id: "c1", name: "CUST-00001", customer_name: "Acme" }]);
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/v1/resource/crm.Customer/search?q=acme&limit=10");
    expect((init.headers as Record<string, string>).authorization).toBe("Bearer token");
  });

  it("aborts a stale link search", async () => {
    const fetchMock = vi.fn(async (_url: string, init?: RequestInit) => {
      init?.signal?.throwIfAborted();
      return jsonResponse({ items: [] });
    });
    vi.stubGlobal("fetch", fetchMock);
    const api = createApiClient({ baseUrl: "", getToken: () => "token" });
    const controller = new AbortController();
    controller.abort();

    await expect(
      api.searchLinks("crm.Customer", "ac", { signal: controller.signal }),
    ).rejects.toThrow();
  });
});

describe("tenant theme endpoints (issue #109)", () => {
  const theme = {
    id: "acme",
    name: "Acme",
    override: { extends: "justerp" },
    css: ":root{}",
    etag: '"abc"',
  };

  it("fetches the theme with the cached ETag and surfaces 304", async () => {
    const fetchMock = vi.fn(async () => jsonResponse(theme, { etag: '"abc"' }));
    vi.stubGlobal("fetch", fetchMock);
    const api = createApiClient({ baseUrl: "", getToken: () => "token" });

    const result = await api.getTheme({ etag: '"cached"' });

    expect(result.data).toEqual(theme);
    expect(result.etag).toBe('"abc"');
    expect(result.notModified).toBe(false);
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/v1/meta/theme");
    expect((init.headers as Record<string, string>)["if-none-match"]).toBe('"cached"');
  });

  it("reports a 304 as not modified with the cached ETag", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(null, { status: 304 })),
    );
    const api = createApiClient({ baseUrl: "", getToken: () => "token" });

    const result = await api.getTheme({ etag: '"cached"' });

    expect(result.notModified).toBe(true);
    expect(result.etag).toBe('"cached"');
  });

  it("saves the override and surfaces every 400 issue as field errors", async () => {
    const fetchMock = vi.fn(async () =>
      jsonResponse({ errors: [{ field: "extends", message: 'extends "acme"' }] }, { status: 400 }),
    );
    vi.stubGlobal("fetch", fetchMock);
    const api = createApiClient({ baseUrl: "", getToken: () => "token" });

    const error = await api.putTheme({ extends: "acme" }).then(
      () => null,
      (caught: unknown) => caught,
    );
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBe(400);
    expect((error as ApiError).fieldErrors).toEqual([
      { field: "extends", message: 'extends "acme"' },
    ]);
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/v1/meta/theme");
    expect(init.method).toBe("PUT");
  });

  it("deletes the theme with DELETE", async () => {
    const fetchMock = vi.fn(async () => noContent());
    vi.stubGlobal("fetch", fetchMock);
    const api = createApiClient({ baseUrl: "", getToken: () => "token" });

    await api.deleteTheme();

    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/v1/meta/theme");
    expect(init.method).toBe("DELETE");
  });

  it("fetches a company's effective theme with ETag and 304 support", async () => {
    const companyTheme = { ...theme, company_id: "company-1", company_layer: null };
    const fetchMock = vi.fn(async () => jsonResponse(companyTheme, { etag: '"def"' }));
    vi.stubGlobal("fetch", fetchMock);
    const api = createApiClient({ baseUrl: "", getToken: () => "token" });

    const result = await api.getCompanyTheme("company-1", { etag: '"cached"' });

    expect(result.data).toEqual(companyTheme);
    expect(result.etag).toBe('"def"');
    expect(result.notModified).toBe(false);
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/v1/meta/theme/companies/company-1");
    expect((init.headers as Record<string, string>)["if-none-match"]).toBe('"cached"');

    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(null, { status: 304 })),
    );
    const cached = await api.getCompanyTheme("company-1", { etag: '"cached"' });
    expect(cached.notModified).toBe(true);
  });

  it("saves and resets a company's theme layer", async () => {
    const fetchMock = vi.fn(async () => jsonResponse(theme));
    vi.stubGlobal("fetch", fetchMock);
    const api = createApiClient({ baseUrl: "", getToken: () => "token" });

    await api.putCompanyTheme("company-1", { extends: "justerp" });
    const [putUrl, putInit] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(putUrl).toBe("/api/v1/meta/theme/companies/company-1");
    expect(putInit.method).toBe("PUT");
    expect(putInit.body).toBe(JSON.stringify({ extends: "justerp" }));

    await api.deleteCompanyTheme("company-1");
    const [deleteUrl, deleteInit] = fetchMock.mock.calls[1] as unknown as [string, RequestInit];
    expect(deleteUrl).toBe("/api/v1/meta/theme/companies/company-1");
    expect(deleteInit.method).toBe("DELETE");
  });

  it("reads and persists the caller's theme mode", async () => {
    const fetchMock = vi.fn(async () => jsonResponse({ mode: "dark" }));
    vi.stubGlobal("fetch", fetchMock);
    const api = createApiClient({ baseUrl: "", getToken: () => "token" });

    await expect(api.getThemeMode()).resolves.toEqual({ mode: "dark" });
    await expect(api.putThemeMode("light")).resolves.toEqual({ mode: "dark" });
    const [, putInit] = fetchMock.mock.calls[1] as unknown as [string, RequestInit];
    expect(putInit.method).toBe("PUT");
    expect(putInit.body).toBe(JSON.stringify({ mode: "light" }));
  });

  it("reads tenant and company branding", async () => {
    const branding = { logo: null, favicon: null };
    const fetchMock = vi.fn(async () => jsonResponse(branding));
    vi.stubGlobal("fetch", fetchMock);
    const api = createApiClient({ baseUrl: "", getToken: () => "token" });

    await expect(api.getBranding()).resolves.toEqual(branding);
    await expect(api.getCompanyBranding("company-1")).resolves.toEqual(branding);
    const [companyUrl] = fetchMock.mock.calls[1] as unknown as [string, RequestInit];
    expect(companyUrl).toBe("/api/v1/meta/branding/companies/company-1");
  });

  it("uploads and removes brand assets as multipart form data", async () => {
    const asset = { media_type: "image/png", byte_size: 8, updated_at: "t", url: "/u" };
    const fetchMock = vi.fn(async () => jsonResponse(asset));
    vi.stubGlobal("fetch", fetchMock);
    const api = createApiClient({ baseUrl: "", getToken: () => "token" });
    const file = new File(["01234567"], "logo.png", { type: "image/png" });

    await expect(api.putBrandAsset("logo", file)).resolves.toEqual(asset);
    const [putUrl, putInit] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(putUrl).toBe("/api/v1/meta/branding/logo");
    expect(putInit.method).toBe("PUT");
    expect(putInit.body).toBeInstanceOf(FormData);

    await api.deleteBrandAsset("favicon");
    const [deleteUrl, deleteInit] = fetchMock.mock.calls[1] as unknown as [string, RequestInit];
    expect(deleteUrl).toBe("/api/v1/meta/branding/favicon");
    expect(deleteInit.method).toBe("DELETE");

    await api.putCompanyBrandAsset("company-1", "favicon", file);
    const [companyPutUrl] = fetchMock.mock.calls[2] as unknown as [string, RequestInit];
    expect(companyPutUrl).toBe("/api/v1/meta/branding/companies/company-1/favicon");

    await api.deleteCompanyBrandAsset("company-1", "logo");
    const [companyDeleteUrl, companyDeleteInit] = fetchMock.mock.calls[3] as unknown as [
      string,
      RequestInit,
    ];
    expect(companyDeleteUrl).toBe("/api/v1/meta/branding/companies/company-1/logo");
    expect(companyDeleteInit.method).toBe("DELETE");
  });
});

describe("user management endpoints (issue 215)", () => {
  it("lists users with search, status and paging params", async () => {
    const fetchMock = vi.fn(async () => jsonResponse({ users: [], total: 0 }));
    vi.stubGlobal("fetch", fetchMock);
    const api = createApiClient({ baseUrl: "", getToken: () => "token" });

    await expect(
      api.listUsers({ search: "ann", status: "active", limit: 50, offset: 10 }),
    ).resolves.toEqual({ users: [], total: 0 });
    const [url] = fetchMock.mock.calls[0] as unknown as [string];
    expect(url).toBe("/api/v1/users?search=ann&status=active&limit=50&offset=10");
  });

  it("invites, accepts and edits the profile", async () => {
    const fetchMock = vi.fn(async (url: string) => {
      if (url === "/api/v1/users/invite") {
        return jsonResponse({ id: "inv-1", status: "pending" }, { status: 201 });
      }
      if (url === "/api/v1/invitations/accept") {
        return jsonResponse({ tenant_id: "tenant-9" });
      }
      return jsonResponse({ id: "user-2", email: "m@test.example" });
    });
    vi.stubGlobal("fetch", fetchMock);
    const api = createApiClient({ baseUrl: "", getToken: () => "token" });

    await expect(
      api.inviteUser({ email: "n@test.example", role_ids: ["r1"] }),
    ).resolves.toMatchObject({ id: "inv-1" });
    await expect(api.acceptInvitation("inv-1")).resolves.toEqual({
      tenant_id: "tenant-9",
    });
    await expect(api.updateProfile({ language: "de" })).resolves.toMatchObject({
      email: "m@test.example",
    });
    const [, init] = fetchMock.mock.calls[1] as unknown as [string, RequestInit];
    expect(init.method).toBe("POST");
    expect(init.body).toBe(JSON.stringify({ invitation_id: "inv-1" }));
  });

  it("signs out everywhere without signing the shell out on 401", async () => {
    const onUnauthorized = vi.fn();
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response("", { status: 401 })),
    );
    const api = createApiClient({ baseUrl: "", getToken: () => "token", onUnauthorized });

    await expect(api.signOutEverywhere()).rejects.toMatchObject({ status: 401 });
    expect(onUnauthorized).not.toHaveBeenCalled();
  });
});

describe("lifecycle actions (issue #272)", () => {
  it("sends the version with an Idempotency-Key header", async () => {
    const fetchMock = vi.fn(async () => jsonResponse({ id: "1", version: 3, docstatus: 1 }));
    vi.stubGlobal("fetch", fetchMock);
    const api = createApiClient({ baseUrl: "", getToken: () => "token" });

    const saved = await api.runTransition(
      "sales.SalesOrder",
      "1",
      "submit",
      { version: 2 },
      { idempotencyKey: "op-1" },
    );

    expect(saved).toMatchObject({ version: 3 });
    const [path, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(path).toBe("/api/v1/resource/sales.SalesOrder/1/actions/submit");
    expect(init.body).toBe(JSON.stringify({ version: 2 }));
    expect((init.headers as Record<string, string>)["Idempotency-Key"]).toBe("op-1");
  });

  it("omits the Idempotency-Key header when the caller passes none", async () => {
    const fetchMock = vi.fn(async () => jsonResponse({ id: "1", version: 3, docstatus: 1 }));
    vi.stubGlobal("fetch", fetchMock);
    const api = createApiClient({ baseUrl: "", getToken: () => "token" });

    await api.runTransition("sales.SalesOrder", "1", "submit", { version: 2 });

    const [, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(init.headers as Record<string, string>).not.toHaveProperty("Idempotency-Key");
  });

  it("mints a unique key per call", async () => {
    const { newIdempotencyKey } = await import("../src/api-client.js");
    const seen = new Set([newIdempotencyKey(), newIdempotencyKey(), newIdempotencyKey()]);
    expect(seen.size).toBe(3);
    for (const key of seen) expect(key.length).toBeGreaterThan(0);
  });
});

describe("server error messages (issue #272)", () => {
  it("surfaces the server title for unexpected statuses", async () => {
    const fetchMock = vi.fn(async () => jsonResponse({ title: "hook exploded" }, { status: 500 }));
    vi.stubGlobal("fetch", fetchMock);
    const api = createApiClient({ baseUrl: "", getToken: () => "token" });

    const error = await api.runTransition("sales.SalesOrder", "1", "submit", { version: 2 }).then(
      () => null,
      (caught: unknown) => caught,
    );
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBe(500);
    expect((error as ApiError).message).toBe("hook exploded");
  });
});

describe("Accept-Language on every language-sensitive fetch site", () => {
  function languageAwareFetch(): ReturnType<typeof vi.fn> {
    const mock = vi.fn(async (url: string) => {
      if (url.includes("/meta/theme")) {
        return jsonResponse({
          id: "justerp",
          name: "JustERP",
          override: null,
          css: "",
          etag: '"x"',
        });
      }
      if (url.includes("/views/form")) {
        return jsonResponse({ key: "crm.Customer.form", view_type: "form", layout: [] });
      }
      if (url.includes("/meta/crm.Customer")) {
        return jsonResponse({ key: "crm.Customer", label: "Customer", fields: [], views: {} });
      }
      return new Response(new Blob(["logo"]), {
        status: 200,
        headers: { "Content-Type": "image/png" },
      });
    });
    vi.stubGlobal("fetch", mock);
    return mock;
  }

  it("sends the language on getMeta, getView, the theme and brand bytes", async () => {
    const fetchMock = languageAwareFetch();
    const api = createApiClient({
      baseUrl: "",
      getToken: () => "token",
      getLanguage: () => "hu",
    });

    await api.getMeta("crm.Customer");
    await api.getView("crm.Customer", "form");
    await api.getTheme();
    await api.fetchBrandAssetBytes("/api/v1/meta/branding/logo/content");

    expect(fetchMock).toHaveBeenCalledTimes(4);
    for (const [, init] of fetchMock.mock.calls as unknown as [string, RequestInit][]) {
      expect((init.headers as Record<string, string>)["accept-language"]).toBe("hu");
    }
  });
});

describe("a refused token", () => {
  afterEach(() => vi.unstubAllGlobals());

  /** An API that accepts only `good` and records what it was sent. */
  function stubApi(good: string) {
    const sent: { token: string | null; body: unknown }[] = [];
    vi.stubGlobal("fetch", (_url: string, init: RequestInit) => {
      const token = new Headers(init.headers).get("authorization");
      sent.push({ token, body: init.body });
      const ok = token === `Bearer ${good}`;
      return Promise.resolve(new Response(ok ? "{}" : "{}", { status: ok ? 200 : 401 }));
    });
    return sent;
  }

  it("is renewed, and the request sent once more with its body", async () => {
    const sent = stubApi("new");
    const onUnauthorized = vi.fn();
    const renewToken = vi.fn(() => Promise.resolve("new"));
    const api = createApiClient({ baseUrl: "", getToken: () => "old", renewToken, onUnauthorized });

    await api.updateDocument("test.Order", "1", { reference: "kept", version: 1 });

    expect(renewToken).toHaveBeenCalledWith("old", true);
    expect(sent.map(({ token }) => token)).toEqual(["Bearer old", "Bearer new"]);
    expect(sent[1]?.body).toBe(sent[0]?.body);
    expect(onUnauthorized).not.toHaveBeenCalled();
  });

  it.each([null, "old", "also-bad"])("signs out once when renewing gives %s", async (renewed) => {
    const sent = stubApi("good");
    const onUnauthorized = vi.fn();
    const api = createApiClient({
      baseUrl: "",
      getToken: () => "old",
      renewToken: () => Promise.resolve(renewed),
      onUnauthorized,
    });

    await expect(api.getMe()).rejects.toMatchObject({ status: 401 });

    expect(onUnauthorized).toHaveBeenCalledOnce();
    expect(sent).toHaveLength(renewed === "also-bad" ? 2 : 1);
  });

  it("fails the request, and signs nobody out, when the session changed hands", async () => {
    const sent = stubApi("new");
    const onUnauthorized = vi.fn();
    const renewToken = vi.fn(() => Promise.reject(new Error("another tenant")));
    const api = createApiClient({ baseUrl: "", getToken: () => "old", renewToken, onUnauthorized });

    await expect(api.getMe()).rejects.toThrow("another tenant");

    expect(renewToken).toHaveBeenCalledWith("old", false);
    expect(sent).toHaveLength(1);
    expect(onUnauthorized).not.toHaveBeenCalled();
  });

  it("is renewed for metadata and brand files too", async () => {
    const sent = stubApi("new");
    const api = createApiClient({
      baseUrl: "",
      getToken: () => "old",
      renewToken: () => Promise.resolve("new"),
    });
    await api.getMeta("test.Order");
    await api.getView("test.Order", "form");
    await api.getTheme({});
    await api.fetchBrandAssetBytes("/api/v1/meta/branding/logo");
    expect(sent.filter(({ token }) => token === "Bearer new")).toHaveLength(4);
  });
});
