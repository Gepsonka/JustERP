import { describe, expect, it } from "vitest";
import { isCacheableRequest, isStorableResponse } from "./cachePolicy.js";

const ORIGIN = "https://erp.example";
const ASSET = `${ORIGIN}/assets/index-D5LYr9Bi.js`;

describe("isCacheableRequest", () => {
  it.each([ASSET, `${ORIGIN}/assets/index-lj91XJ88.css`, `${ORIGIN}/assets/pt-BR-B1EoL6SM.js`])(
    "accepts the content-hashed build file %s",
    (url) => {
      expect(isCacheableRequest(new Request(url), ORIGIN)).toBe(true);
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
    ["a build file with a query", `${ASSET}?user=1`],
    ["other origins (file storage)", "https://files.example/assets/index-D5LYr9Bi.js"],
  ])("refuses %s", (_what, url) => {
    expect(isCacheableRequest(new Request(url), ORIGIN)).toBe(false);
  });

  it("refuses writes, partial reads and anything that carries credentials in a header", () => {
    expect(isCacheableRequest(new Request(ASSET, { method: "POST" }), ORIGIN)).toBe(false);
    for (const header of ["Authorization", "Range"]) {
      const request = new Request(ASSET, { headers: { [header]: "x" } });
      expect(isCacheableRequest(request, ORIGIN)).toBe(false);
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
