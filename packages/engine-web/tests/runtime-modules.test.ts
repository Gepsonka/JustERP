import { describe, expect, it } from "vitest";
import { defineFrontendModule } from "../src/define-module.js";
import { FrontendRegistry } from "../src/registry.js";
import {
  checkSharedRanges,
  compareVersions,
  loadRuntimeModules,
  orderRuntimeModules,
  parseFrontendModulesResponse,
  parseSri,
  runtimeModuleInfoSchema,
  selectRuntimeModules,
  sha384Sri,
  verifyBundleSignature,
  verifySignature,
  verifySriBytes,
  type RuntimeModuleInfo,
} from "../src/runtime-modules.js";

const encoder = new TextEncoder();

function info(overrides?: Partial<RuntimeModuleInfo>): RuntimeModuleInfo {
  return {
    module: "xrt",
    version: "0.1.0",
    entry: "/api/v1/frontend-modules/xrt/0.1.0/index.js",
    integrity: "sha384-AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
    shared: {},
    depends: [],
    signature: null,
    files: [],
    pages: [],
    routes: [],
    missing_depends: [],
    ...overrides,
  };
}

describe("compareVersions", () => {
  it.each([
    ["0.1.0", "0.1.0", 0],
    ["0.1.1", "0.1.0", 1],
    ["0.1.0", "0.2.0", -1],
    ["1.10.0", "1.9.9", 1],
    ["1.0.0", "1.0.0-beta", 1],
    ["1.0.0-alpha", "1.0.0-beta", -1],
    ["2.0", "2.0.0", 0],
  ])("compares %s with %s", (left, right, expected) => {
    expect(compareVersions(left, right)).toBe(expected);
  });
});

describe("selectRuntimeModules", () => {
  it("loads runtime modules absent from the build", () => {
    const { toLoad, skipped } = selectRuntimeModules([], [info()]);
    expect(toLoad).toHaveLength(1);
    expect(skipped).toHaveLength(0);
  });

  it("lets a strictly newer runtime bundle replace the bundled module", () => {
    const { toLoad, skipped } = selectRuntimeModules(
      [{ name: "xrt", version: "0.1.0" }],
      [info({ version: "0.2.0" })],
    );
    expect(toLoad.map((item) => item.version)).toEqual(["0.2.0"]);
    expect(skipped).toHaveLength(0);
  });

  it("loads once when the bundled module is same or newer", () => {
    const { toLoad, skipped } = selectRuntimeModules(
      [
        { name: "same", version: "0.2.0" },
        { name: "newer", version: "0.3.0" },
      ],
      [info({ module: "same", version: "0.2.0" }), info({ module: "newer", version: "0.2.0" })],
    );
    expect(toLoad).toHaveLength(0);
    expect(skipped.map((item) => item.module)).toEqual(["same", "newer"]);
  });

  it("never lets a runtime bundle win over a bundled module without a version", () => {
    const { toLoad } = selectRuntimeModules([{ name: "xrt", version: "" }], [info()]);
    expect(toLoad).toHaveLength(0);
  });
});

describe("orderRuntimeModules", () => {
  it("orders dependencies before dependents", () => {
    const { ordered, missing } = orderRuntimeModules([
      info({ module: "b", depends: ["a"] }),
      info({ module: "a" }),
    ]);
    expect(ordered.map((item) => item.module)).toEqual(["a", "b"]);
    expect(missing).toHaveLength(0);
  });

  it("counts an installed dependency as there, with a frontend or without", () => {
    const { ordered, missing } = orderRuntimeModules([info({ depends: ["masterdata", "crm"] })]);
    expect(ordered).toHaveLength(1);
    expect(missing).toHaveLength(0);
  });

  it("names the dependencies that are not installed", () => {
    const { ordered, missing } = orderRuntimeModules([
      info({ depends: ["masterdata", "ghost"], missing_depends: ["ghost"] }),
    ]);
    expect(ordered).toHaveLength(0);
    expect(missing).toEqual([{ module: "xrt", missing: ["ghost"] }]);
  });
});

describe("checkSharedRanges", () => {
  it("accepts matching majors", () => {
    expect(checkSharedRanges({ react: "19.1.0" }, { react: "19.0.0" })).toEqual([]);
  });

  it("refuses a major mismatch with a clear message", () => {
    const problems = checkSharedRanges({ react: "19.0.0" }, { react: "18.3.1" });
    expect(problems).toHaveLength(1);
    expect(problems[0]).toContain("react");
    expect(problems[0]).toContain("19.0.0");
    expect(problems[0]).toContain("18.3.1");
  });

  it("ignores dependencies outside the shared set", () => {
    expect(checkSharedRanges({ "some-lib": "0.2.0" }, { "some-lib": "0.3.0" })).toEqual([]);
  });

  it("reports a shared dependency the shell does not provide", () => {
    expect(checkSharedRanges({ react: "19.0.0" }, {})[0]).toMatch(/not provided/);
  });

  it("ignores shared dependencies the bundle does not use", () => {
    expect(checkSharedRanges({}, { react: "19.0.0" })).toEqual([]);
  });
});

describe("SRI verification", () => {
  it("round-trips bytes through sha384Sri and verifySriBytes", async () => {
    const data = encoder.encode("export default {name: 'xrt'};");
    const integrity = await sha384Sri(data);
    await expect(verifySriBytes(data, integrity)).resolves.toBeUndefined();
  });

  it("refuses tampered bytes without breaking", async () => {
    const data = encoder.encode("original bundle source");
    const integrity = await sha384Sri(data);
    await expect(
      verifySriBytes(encoder.encode("original bundle sourcE"), integrity),
    ).rejects.toThrow(/integrity mismatch/);
  });

  it("rejects malformed integrity values", () => {
    expect(() => parseSri("md5-aaaa")).toThrow(/unsupported integrity/);
    expect(() => parseSri("sha384-!!!")).toThrow(/unsupported integrity/);
    expect(() => parseSri("sha384-YQ==")).toThrow(/not a SHA-384 digest/);
  });
});

describe("signature verification", () => {
  async function keypair(): Promise<{
    publicJwk: Record<string, unknown>;
    sign: (data: Uint8Array) => Promise<string>;
  }> {
    const pair = await crypto.subtle.generateKey({ name: "Ed25519" }, true, ["sign", "verify"]);
    const publicJwk = (await crypto.subtle.exportKey("jwk", pair.publicKey)) as Record<
      string,
      unknown
    >;
    return {
      publicJwk,
      sign: async (data: Uint8Array) => {
        const signature = await crypto.subtle.sign(
          { name: "Ed25519" },
          pair.privateKey,
          data as Uint8Array<ArrayBuffer>,
        );
        const bytes = new Uint8Array(signature);
        let binary = "";
        for (const byte of bytes) binary += String.fromCharCode(byte);
        return btoa(binary);
      },
    };
  }

  it("verifies a signature made by the matching key", async () => {
    const { publicJwk, sign } = await keypair();
    const data = encoder.encode("bundle entry source");
    const signature = await sign(data);
    await expect(verifySignature(data, signature, publicJwk)).resolves.toBeUndefined();
  });

  it("verifies a list-provided signature against the configured key", async () => {
    const { publicJwk, sign } = await keypair();
    const data = encoder.encode("bundle entry source");
    const signed = info({ signature: { key_id: "2026-11", value: await sign(data) } });
    await expect(
      verifyBundleSignature(data, signed, {
        required: true,
        key_id: "2026-11",
        public_key: publicJwk,
      }),
    ).resolves.toBeUndefined();
  });

  it("refuses bytes signed by another key", async () => {
    const { publicJwk } = await keypair();
    const { sign } = await keypair();
    const data = encoder.encode("bundle entry source");
    await expect(verifySignature(data, await sign(data), publicJwk)).rejects.toThrow(
      /verification failed/,
    );
  });

  it("requires a signature when the deployment mandates it", async () => {
    await expect(
      verifyBundleSignature(encoder.encode("x"), info(), {
        required: true,
        key_id: "2026-11",
        public_key: null,
      }),
    ).rejects.toThrow(/signatures are required/);
  });

  it("trusts installed bundles without a signature when not required", async () => {
    await expect(
      verifyBundleSignature(encoder.encode("x"), info(), {
        required: false,
        key_id: null,
        public_key: null,
      }),
    ).resolves.toBeUndefined();
  });

  it("refuses a signed bundle while no public key is configured", async () => {
    await expect(
      verifyBundleSignature(encoder.encode("x"), infoWithSignature(), {
        required: false,
        key_id: null,
        public_key: null,
      }),
    ).rejects.toThrow(/no public key is configured/);
  });

  function infoWithSignature(): RuntimeModuleInfo {
    return info({ signature: { key_id: "2026-11", value: "AAAA" } });
  }
});

describe("parseFrontendModulesResponse", () => {
  it("accepts a full response", () => {
    const parsed = parseFrontendModulesResponse({
      modules: [info()],
      signing: { required: true, key_id: "2026-11", public_key: null },
    });
    expect(parsed.modules).toHaveLength(1);
    expect(parsed.signing.required).toBe(true);
  });

  it("reads a signed module as the API sends it", () => {
    const parsed = parseFrontendModulesResponse({
      modules: [{ ...info(), signature: { key_id: "2026-11", value: "AAAA" } }],
      signing: { required: true, key_id: "2026-11", public_key: null },
    });
    expect(parsed.modules.map((mod) => mod.signature)).toEqual([
      { key_id: "2026-11", value: "AAAA" },
    ]);
  });

  it("rejects an answer without the list or the trust config", () => {
    expect(() => parseFrontendModulesResponse({})).toThrow(/Invalid frontend-modules response/);
    expect(() => parseFrontendModulesResponse({ modules: [] })).toThrow(/signing/);
    expect(() =>
      parseFrontendModulesResponse({ entries: [], signing: { required: false } }),
    ).toThrow(/modules/);
  });

  it("rejects a malformed module entry", () => {
    expect(() => parseFrontendModulesResponse({ modules: [{ module: "xrt" }] })).toThrow(
      /Invalid frontend-modules response/,
    );
  });
});

describe("loadRuntimeModules", () => {
  function Page(): null {
    return null;
  }

  async function sourceFor(text: string): Promise<{ bytes: Uint8Array; integrity: string }> {
    const bytes = encoder.encode(text);
    return { bytes, integrity: await sha384Sri(bytes) };
  }

  it("verifies, imports and registers a bundle", async () => {
    const { bytes, integrity } = await sourceFor("ok");
    const registry = new FrontendRegistry();
    const seen: string[] = [];
    const { loaded, failures } = await loadRuntimeModules(
      [info({ integrity })],
      [],
      { required: false, key_id: null, public_key: null },
      {
        fetchBundleSource: async (item) => {
          seen.push(item.module);
          return bytes;
        },
        importBundle: async () =>
          defineFrontendModule({
            name: "xrt",
            navigation: [{ section: "Extras", label: "XRT", path: "/xrt" }],
            routes: [{ path: "/xrt", component: Page }],
          }),
        sharedVersions: {},
        registry,
      },
    );
    expect(seen).toEqual(["xrt"]);
    expect(failures).toEqual([]);
    expect(loaded.map((item) => item.module)).toEqual(["xrt"]);
    expect(registry.getNavigation().map((entry) => entry.path)).toEqual(["/xrt"]);
    expect(registry.getRoutes().map((route) => route.path)).toEqual(["/xrt"]);
  });

  it("refuses a tampered bundle and keeps the shell working", async () => {
    const { integrity } = await sourceFor("original");
    const registry = new FrontendRegistry();
    let imported = false;
    const { loaded, failures } = await loadRuntimeModules(
      [info({ integrity })],
      [],
      { required: false, key_id: null, public_key: null },
      {
        fetchBundleSource: async () => encoder.encode("tampered!"),
        importBundle: async () => {
          imported = true;
          return defineFrontendModule({ name: "xrt" });
        },
        sharedVersions: {},
        registry,
      },
    );
    expect(loaded).toEqual([]);
    expect(imported).toBe(false);
    expect(failures).toHaveLength(1);
    expect(failures[0]?.reason).toMatch(/integrity mismatch/);
    expect(registry.getModuleNames()).toEqual([]);
  });

  it("refuses a bundle built against incompatible shared dependencies", async () => {
    const registry = new FrontendRegistry();
    let fetched = false;
    const { loaded, failures } = await loadRuntimeModules(
      [info({ shared: { react: "19.0.0" } })],
      [],
      { required: false, key_id: null, public_key: null },
      {
        fetchBundleSource: async () => {
          fetched = true;
          return new Uint8Array();
        },
        importBundle: async () => defineFrontendModule({ name: "xrt" }),
        sharedVersions: { react: "18.3.1" },
        registry,
      },
    );
    expect(loaded).toEqual([]);
    expect(fetched).toBe(false);
    expect(failures[0]?.reason).toMatch(/incompatible shared dependencies/);
  });

  it("loads dependencies before dependents", async () => {
    const order: string[] = [];
    const registry = new FrontendRegistry();
    const entryA = encoder.encode("a");
    const entryB = encoder.encode("b");
    const { failures } = await loadRuntimeModules(
      [
        info({
          module: "b",
          version: "1.0.0",
          depends: ["a"],
          integrity: await sha384Sri(entryB),
        }),
        info({ module: "a", version: "1.0.0", integrity: await sha384Sri(entryA) }),
      ],
      [],
      { required: false, key_id: null, public_key: null },
      {
        fetchBundleSource: async (item) => encoder.encode(item.module),
        importBundle: async (item) => {
          order.push(item.module);
          return defineFrontendModule({ name: item.module });
        },
        sharedVersions: {},
        registry,
      },
    );
    expect(failures).toEqual([]);
    expect(order).toEqual(["a", "b"]);
  });

  it("replaces a bundled module only when the runtime bundle is newer", async () => {
    const registry = new FrontendRegistry();
    registry.registerModule(defineFrontendModule({ name: "xrt" }));
    const { bytes, integrity } = await sourceFor("newer");
    const { loaded, failures } = await loadRuntimeModules(
      [info({ version: "0.2.0", integrity })],
      [{ name: "xrt", version: "0.1.0" }],
      { required: false, key_id: null, public_key: null },
      {
        fetchBundleSource: async () => bytes,
        importBundle: async () =>
          defineFrontendModule({
            name: "xrt",
            routes: [{ path: "/xrt", component: Page }],
          }),
        sharedVersions: {},
        registry,
      },
    );
    expect(failures).toEqual([]);
    expect(loaded.map((item) => item.version)).toEqual(["0.2.0"]);
    expect(registry.getRoutes().map((route) => route.path)).toEqual(["/xrt"]);
  });

  it("records a module whose bundle registers under another name", async () => {
    const { bytes, integrity } = await sourceFor("mismatch");
    const { loaded, failures } = await loadRuntimeModules(
      [info({ integrity })],
      [],
      { required: false, key_id: null, public_key: null },
      {
        fetchBundleSource: async () => bytes,
        importBundle: async () => defineFrontendModule({ name: "other" }),
        sharedVersions: {},
      },
    );
    expect(loaded).toEqual([]);
    expect(failures[0]?.reason).toMatch(/registers as "other"/);
  });

  it("requires a signature when the deployment mandates it", async () => {
    const { bytes, integrity } = await sourceFor("unsigned");
    const { failures } = await loadRuntimeModules(
      [info({ integrity })],
      [],
      { required: true, key_id: "2026-11", public_key: null },
      {
        fetchBundleSource: async () => bytes,
        importBundle: async () => defineFrontendModule({ name: "xrt" }),
        sharedVersions: {},
      },
    );
    expect(failures[0]?.reason).toMatch(/signatures are required/);
  });
});

describe("runtimeModuleInfoSchema entry", () => {
  const base = {
    module: "xrt",
    version: "0.1.0",
    integrity: "sha384-AAAA",
  };

  it("accepts the platform bundle store path", () => {
    const parsed = runtimeModuleInfoSchema.safeParse({
      ...base,
      entry: "/api/v1/frontend-modules/xrt/0.1.0/index.js",
    });
    expect(parsed.success).toBe(true);
  });

  it.each([
    "//evil.example/index.js",
    "https://evil.example/index.js",
    "/static/index.js",
    "/api/v1/frontend-modules//evil/index.js",
    "javascript:alert(1)",
  ])("refuses %s before any fetch", (entry) => {
    expect(runtimeModuleInfoSchema.safeParse({ ...base, entry }).success).toBe(false);
  });
});
