import type { RuntimeModuleInfo } from "@justerp/engine";
import { beforeEach, describe, expect, it } from "vitest";
import { ensureRuntimeStylesheet, runtimeStylesheets } from "./runtime.js";

function info(): RuntimeModuleInfo {
  return {
    module: "xrt",
    version: "0.1.0",
    entry: "/api/v1/frontend-modules/xrt/0.1.0/index.js",
    integrity: "sha384-AAAA",
    shared: {},
    depends: [],
    signature: null,
    files: [
      { path: "index.js", sha384: "sha384-AAAA", size: 10 },
      { path: "style.css", sha384: "sha384-BBBB", size: 20 },
    ],
    pages: [],
    routes: [],
    missing_depends: [],
  };
}

beforeEach(() => {
  for (const link of document.querySelectorAll("link[data-runtime-module]")) {
    link.remove();
  }
});

describe("runtimeStylesheets", () => {
  it("resolves stylesheet URLs beside the bundle entry", () => {
    expect(runtimeStylesheets(info())).toEqual([
      {
        href: "/api/v1/frontend-modules/xrt/0.1.0/style.css",
        integrity: "sha384-BBBB",
      },
    ]);
  });

  it("ignores bundles without stylesheets", () => {
    expect(runtimeStylesheets({ ...info(), files: [] })).toEqual([]);
  });
});

describe("ensureRuntimeStylesheet", () => {
  it("injects a verifiable stylesheet link exactly once", () => {
    ensureRuntimeStylesheet("/api/v1/frontend-modules/xrt/0.1.0/style.css", "sha384-BBBB");
    ensureRuntimeStylesheet("/api/v1/frontend-modules/xrt/0.1.0/style.css", "sha384-BBBB");

    const links = document.querySelectorAll('link[data-runtime-module][rel="stylesheet"]');
    expect(links).toHaveLength(1);
    expect(links[0]?.getAttribute("href")).toBe("/api/v1/frontend-modules/xrt/0.1.0/style.css");
    expect(links[0]?.getAttribute("integrity")).toBe("sha384-BBBB");
    expect(links[0]?.getAttribute("crossorigin")).toBe("anonymous");
  });
});
