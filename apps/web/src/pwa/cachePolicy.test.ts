import { describe, expect, it } from "vitest";
import { isAppNavigation, isCacheableRequest, isStorableResponse } from "./cachePolicy.js";

const ORIGIN = "https://erp.example";
const ASSET = `${ORIGIN}/assets/index-D5LYr9Bi.js`;
const BUILD_FILES = new Set([
  "/assets/index-D5LYr9Bi.js",
  "/assets/index-lj91XJ88.css",
  "/assets/pt-BR-B1EoL6SM.js",
]);

describe("isCacheableRequest", () => {
  it.each([ASSET, `${ORIGIN}/assets/index-lj91XJ88.css`, `${ORIGIN}/assets/pt-BR-B1EoL6SM.js`])(
    "accepts the content-hashed build file %s",
    (url) => {
      expect(isCacheableRequest(new Request(url), ORIGIN, BUILD_FILES)).toBe(true);
    },
  );

  it.each([
    ["API answers", `${ORIGIN}/api/v1/resource/crm.Customer`],
    ["an API path that looks like a build file", `${ORIGIN}/api/assets/index-D5LYr9Bi.js`],
    ["runtime module bundles", `${ORIGIN}/api/v1/modules/crm/index-D5LYr9Bi.js`],
    ["the session", `${ORIGIN}/auth/get-session`],
    ["access tokens", `${ORIGIN}/auth/token`],
    ["the app page", `${ORIGIN}/`],
    ["the worker itself", `${ORIGIN}/sw.js`],
    ["shared modules, whose names stay the same", `${ORIGIN}/shared/justerp-ui-0.1.0.js`],
    ["files without a content hash", `${ORIGIN}/assets/logo.png`],
    ["a document whose name looks hashed", `${ORIGIN}/assets/t-customer-contract.pdf`],
    ["a file of another build", `${ORIGIN}/assets/index-AAAAAAAA.js`],
    ["a build file with a query", `${ASSET}?user=1`],
    ["other origins (file storage)", "https://files.example/assets/index-D5LYr9Bi.js"],
  ])("refuses %s", (_what, url) => {
    expect(isCacheableRequest(new Request(url), ORIGIN, BUILD_FILES)).toBe(false);
  });

  it("refuses writes, partial reads and anything that carries credentials in a header", () => {
    expect(isCacheableRequest(new Request(ASSET, { method: "POST" }), ORIGIN, BUILD_FILES)).toBe(
      false,
    );
    for (const header of ["Authorization", "Range"]) {
      const request = new Request(ASSET, { headers: { [header]: "x" } });
      expect(isCacheableRequest(request, ORIGIN, BUILD_FILES)).toBe(false);
    }
  });
});

describe("isStorableResponse", () => {
  function response(init: ResponseInit, type: ResponseType = "basic"): Response {
    const made = new Response("body", init);
    Object.defineProperty(made, "type", { value: type });
    return made;
  }
  const script = { "content-type": "text/javascript" };

  it("accepts a complete file from the app's own server", () => {
    expect(isStorableResponse(response({ headers: script }))).toBe(true);
    const shouted = { "content-type": "Text/JavaScript" };
    expect(isStorableResponse(response({ headers: shouted }))).toBe(true);
  });

  it("refuses the end of a redirect", () => {
    const redirected = response({ headers: script });
    Object.defineProperty(redirected, "redirected", { value: true });
    expect(isStorableResponse(redirected)).toBe(false);
  });

  it("refuses data and HTML however the server spells the headers", () => {
    for (const headers of [
      { "content-type": "TEXT/HTML" },
      { "content-type": "application/json" },
      { "content-type": "application/pdf" },
      { ...script, "cache-control": "No-Store" },
    ]) {
      expect(isStorableResponse(response({ headers }))).toBe(false);
    }
  });

  it("refuses errors, other origins, HTML fallbacks and private answers", () => {
    expect(isStorableResponse(response({ status: 404, headers: script }))).toBe(false);
    expect(isStorableResponse(response({ headers: script }, "opaque"))).toBe(false);
    expect(isStorableResponse(response({ headers: { "content-type": "text/html" } }))).toBe(false);
    expect(
      isStorableResponse(response({ headers: { ...script, "cache-control": "private" } })),
    ).toBe(false);
  });
});

describe("isAppNavigation", () => {
  function navigation(path: string): Request {
    const request = new Request(`${ORIGIN}${path}`);
    Object.defineProperty(request, "mode", { value: "navigate" });
    return request;
  }

  it("covers the app's pages, not the API's or the sign-in service's", () => {
    expect(isAppNavigation(navigation("/app/crm.Customer"))).toBe(true);
    expect(isAppNavigation(navigation("/apps"))).toBe(true);
    expect(isAppNavigation(navigation("/api/v1/docs"))).toBe(false);
    expect(isAppNavigation(navigation("/auth/verify-email"))).toBe(false);
    expect(isAppNavigation(new Request(`${ORIGIN}/app/crm.Customer`))).toBe(false);
  });
});
