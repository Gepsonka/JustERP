import { z } from "zod";
import type { FrontendModule } from "./define-module.js";
import { FrontendRegistry } from "./registry.js";

/**
 * Runtime frontend module loading (ARCHITECTURE.md §17.5, Phase 2).
 *
 * Build-time modules stay the default: they are registered before the
 * shell boots. Runtime modules arrive later, per tenant, from
 * `GET /api/v1/meta/frontend-modules`: the loader below verifies each
 * bundle (shared-dependency ranges, SRI hash, optional Ed25519
 * signature), imports it with dynamic `import()`, and registers it
 * through the same {@link FrontendRegistry} as the bundled modules.
 *
 * Everything here is pure except the WebCrypto verification and the
 * injected import: the shell (`apps/web`) supplies fetching, importing
 * and reporting, so the orchestration stays unit-testable.
 */

/** Bare specifiers the shell serves as shared ES modules (import map). */
export const SHARED_DEPENDENCIES: readonly string[] = [
  "react",
  "react-dom",
  "react-dom/client",
  "react/jsx-runtime",
  "@justerp/engine",
  "@justerp/ui",
  "lucide-react",
  "@tanstack/react-query",
  "@tanstack/react-router",
  "@tanstack/react-table",
  "@tanstack/react-virtual",
  "react-router-dom",
  "react-router",
];

/** One file of a validated bundle, as the list endpoint serves it. */
export const runtimeBundleFileSchema = z.object({
  path: z.string().min(1),
  sha384: z.string().regex(/^sha384-/),
  size: z.number().int().nonnegative(),
});

export type RuntimeBundleFile = z.infer<typeof runtimeBundleFileSchema>;

const runtimeBundleSignatureSchema = z.object({
  keyId: z.string().min(1),
  value: z.string().min(1),
});

export type RuntimeBundleSignature = z.infer<typeof runtimeBundleSignatureSchema>;

/** One enabled runtime module: where to load it and what to check. */
export const runtimeModuleInfoSchema = z.object({
  module: z.string().min(1),
  version: z.string().min(1),
  // Only the platform's own bundle store: a protocol-relative or foreign URL is refused before any fetch.
  entry: z.string().regex(/^\/api\/v1\/frontend-modules\/[^/]/),
  integrity: z.string().regex(/^sha384-/),
  shared: z.record(z.string(), z.string()).default({}),
  depends: z.array(z.string()).default([]),
  signature: runtimeBundleSignatureSchema.nullable().default(null),
  files: z.array(runtimeBundleFileSchema).default([]),
});

export type RuntimeModuleInfo = z.infer<typeof runtimeModuleInfoSchema>;

const runtimeSigningSchema = z.object({
  required: z.boolean().default(false),
  key_id: z.string().nullable().default(null),
  // JWK export of the active Ed25519 public key (`kty: OKP`,
  // `crv: Ed25519`, `x`: base64url); absent while unconfigured.
  public_key: z.record(z.string(), z.unknown()).nullable().default(null),
});

export type RuntimeSigning = z.infer<typeof runtimeSigningSchema>;

export const frontendModulesResponseSchema = z.object({
  modules: z.array(runtimeModuleInfoSchema).default([]),
  signing: runtimeSigningSchema.default({ required: false, key_id: null, public_key: null }),
});

export type FrontendModulesResponse = {
  modules: RuntimeModuleInfo[];
  signing: RuntimeSigning;
};

/**
 * Validate an unknown payload as the frontend-modules response. Throws
 * a descriptive error naming the first problem. The shell treats an
 * invalid shape like "no runtime modules" (and stays on its bundled
 * modules) instead of breaking the page over a backend bug.
 */
export function parseFrontendModulesResponse(payload: unknown): FrontendModulesResponse {
  const parsed = frontendModulesResponseSchema.safeParse(payload);
  if (!parsed.success) {
    const first = parsed.error.issues[0];
    throw new Error(
      `Invalid frontend-modules response${first !== undefined ? `: ${first.path.join(".")} — ${first.message}` : ""}`,
    );
  }
  return { modules: parsed.data.modules, signing: parsed.data.signing };
}

/** A bundled (build-time) module the shell already registered. */
export interface BundledModuleVersion {
  name: string;
  version: string;
}

/** Split `major.minor.patch...` into numeric parts plus the qualifier. */
function splitVersion(version: string): { numbers: number[]; qualifier: string } {
  const [core = "", ...rest] = version.split(/[-+]/);
  const numbers = core.split(".").map((part) => {
    const parsed = Number.parseInt(part, 10);
    return Number.isNaN(parsed) ? 0 : parsed;
  });
  return { numbers, qualifier: rest.join("-") };
}

/**
 * Compare two version strings (`-1`, `0`, `1`): numeric release parts
 * first, then the qualifier (`1.0.0` sorts after `1.0.0-beta`). Pure, so
 * the "runtime wins only if newer" rule is unit-testable.
 */
export function compareVersions(left: string, right: string): number {
  const a = splitVersion(left);
  const b = splitVersion(right);
  const width = Math.max(a.numbers.length, b.numbers.length);
  for (let index = 0; index < width; index += 1) {
    const diff = (a.numbers[index] ?? 0) - (b.numbers[index] ?? 0);
    if (diff !== 0) return diff < 0 ? -1 : 1;
  }
  if (a.qualifier === b.qualifier) return 0;
  if (a.qualifier === "") return 1;
  if (b.qualifier === "") return -1;
  return a.qualifier < b.qualifier ? -1 : 1;
}

/** One runtime module the shell decided to load (or skip, with a reason). */
export interface RuntimeSelection {
  /** Bundles to fetch, verify and import, in dependency order. */
  toLoad: RuntimeModuleInfo[];
  /** Bundles shadowed by a same-or-newer build-time module. */
  skipped: { module: string; version: string; reason: string }[];
}

/**
 * Decide which runtime modules load: a module present in both loads
 * once — the runtime bundle wins only when strictly newer. A bundled
 * module without a known version never loses to a runtime bundle (the
 * build stays the default); an unknown runtime version never wins.
 */
export function selectRuntimeModules(
  bundled: readonly BundledModuleVersion[],
  runtime: readonly RuntimeModuleInfo[],
): RuntimeSelection {
  const byName = new Map(bundled.map((mod) => [mod.name, mod.version]));
  const toLoad: RuntimeModuleInfo[] = [];
  const skipped: RuntimeSelection["skipped"] = [];
  for (const info of runtime) {
    const built = byName.get(info.module);
    if (built === undefined) {
      toLoad.push(info);
      continue;
    }
    if (built === "" || info.version === "" || compareVersions(info.version, built) <= 0) {
      skipped.push({
        module: info.module,
        version: info.version,
        reason: `bundled version ${built === "" ? "unknown" : built} wins over runtime ${info.version}`,
      });
      continue;
    }
    toLoad.push(info);
  }
  return { toLoad, skipped };
}

/**
 * Order runtime modules so dependencies load first (stable by module
 * name). Dependencies that are neither bundled nor in the runtime set
 * fail the dependent with a clear message instead of importing in the
 * wrong order. Pure, so ordering is unit-testable without a browser.
 */
export function orderRuntimeModules(
  modules: readonly RuntimeModuleInfo[],
  bundledNames: readonly string[],
): { ordered: RuntimeModuleInfo[]; missing: { module: string; missing: string }[] } {
  const available = new Set<string>(bundledNames);
  for (const info of modules) available.add(info.module);
  const loadable = modules.filter((info) => info.depends.every((dep) => available.has(dep)));
  const missing = modules
    .filter((info) => !info.depends.every((dep) => available.has(dep)))
    .map((info) => ({
      module: info.module,
      missing: info.depends.filter((dep) => !available.has(dep)).join(", "),
    }));
  const byName = new Map(loadable.map((info) => [info.module, info]));
  const indegree = new Map<string, number>();
  const outgoing = new Map<string, string[]>();
  for (const info of loadable) {
    indegree.set(info.module, 0);
    outgoing.set(info.module, []);
  }
  for (const info of loadable) {
    for (const dep of info.depends) {
      if (!byName.has(dep)) continue;
      indegree.set(info.module, (indegree.get(info.module) as number) + 1);
      (outgoing.get(dep) as string[]).push(info.module);
    }
  }
  const ready = [...indegree.entries()]
    .filter(([, degree]) => degree === 0)
    .map(([name]) => name)
    .sort();
  const ordered: RuntimeModuleInfo[] = [];
  while (ready.length > 0) {
    const name = ready.shift() as string;
    ordered.push(byName.get(name) as RuntimeModuleInfo);
    for (const next of (outgoing.get(name) as string[]).sort()) {
      const remaining = (indegree.get(next) as number) - 1;
      indegree.set(next, remaining);
      if (remaining === 0) ready.push(next);
    }
    ready.sort();
  }
  return { ordered, missing };
}

/**
 * Compare the shared-dependency versions a bundle was built against
 * with the versions the shell serves (mirrors
 * `erp_core.frontend.check_shared_ranges`). Same major must match
 * (same minor while major is 0): a React 19 bundle never runs on a
 * React 18 shell. Returns incompatibilities, empty when the bundle may
 * load.
 */
export function checkSharedRanges(
  builtAgainst: Readonly<Record<string, string>>,
  current: Readonly<Record<string, string>>,
): string[] {
  const problems: string[] = [];
  for (const name of SHARED_DEPENDENCIES) {
    const built = builtAgainst[name];
    if (built === undefined) continue;
    const running = current[name];
    if (running === undefined) {
      problems.push(`shared dependency ${JSON.stringify(name)} is not provided by this shell`);
      continue;
    }
    const builtParts = splitVersion(built).numbers;
    const runningParts = splitVersion(running).numbers;
    if (
      (builtParts[0] ?? 0) !== (runningParts[0] ?? 0) ||
      ((builtParts[0] ?? 0) === 0 && (builtParts[1] ?? 0) !== (runningParts[1] ?? 0))
    ) {
      problems.push(
        `shared dependency ${JSON.stringify(name)} was built against ${built} but the shell serves ${running}`,
      );
    }
  }
  return problems;
}

/** Decoded SRI integrity value (`sha384-<base64>`). */
export interface SriIntegrity {
  algorithm: "sha384";
  digest: Uint8Array;
}

/** Decode an SRI string; throws naming the problem. */
export function parseSri(integrity: string): SriIntegrity {
  const match = /^sha384-([A-Za-z0-9+/]+={0,2})$/.exec(integrity);
  if (match === null) {
    throw new Error(
      `unsupported integrity value ${JSON.stringify(integrity)} (want sha384-<base64>)`,
    );
  }
  const raw = match[1] as string;
  const binary = atob(raw);
  const digest = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index += 1) {
    digest[index] = binary.charCodeAt(index);
  }
  if (digest.length !== 48) {
    throw new Error(`integrity value ${JSON.stringify(integrity)} is not a SHA-384 digest`);
  }
  return { algorithm: "sha384", digest };
}

/** SHA-384 SRI string for bytes (builders and tests). */
export async function sha384Sri(data: Uint8Array): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-384", data as Uint8Array<ArrayBuffer>);
  const bytes = new Uint8Array(digest);
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return `sha384-${btoa(binary)}`;
}

/**
 * Verify bytes against an SRI string. Throws naming a hash mismatch
 * (the tampered bundle is refused) or an unsupported platform (no
 * WebCrypto `subtle`: refuse rather than execute unchecked).
 */
export async function verifySriBytes(data: Uint8Array, integrity: string): Promise<void> {
  const expected = parseSri(integrity);
  if (crypto.subtle === undefined) {
    throw new Error("cannot verify bundle integrity: WebCrypto subtle is unavailable");
  }
  const digest = new Uint8Array(
    await crypto.subtle.digest("SHA-384", data as Uint8Array<ArrayBuffer>),
  );
  if (digest.length !== expected.digest.length) {
    throw new Error("bundle integrity mismatch (tampered bundle refused)");
  }
  let diff = 0;
  for (let index = 0; index < digest.length; index += 1) {
    diff |= (digest[index] as number) ^ (expected.digest[index] as number);
  }
  if (diff !== 0) {
    throw new Error("bundle integrity mismatch (tampered bundle refused)");
  }
}

function base64UrlToBytes(value: string): Uint8Array {
  const padded = value.replace(/-/g, "+").replace(/_/g, "/");
  const binary = atob(padded + "=".repeat((4 - (padded.length % 4)) % 4));
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index += 1) {
    bytes[index] = binary.charCodeAt(index);
  }
  return bytes;
}

/**
 * Verify an Ed25519 signature over raw bundle bytes against a JWK
 * public key (`kty: OKP`, `crv: Ed25519`). Throws with a clear message
 * when the platform cannot verify (no WebCrypto, no Ed25519 support):
 * the loader then refuses the bundle instead of running it unchecked.
 */
export async function verifySignature(
  data: Uint8Array,
  signatureBase64: string,
  publicKey: Readonly<Record<string, unknown>>,
): Promise<void> {
  if (publicKey["kty"] !== "OKP" || publicKey["crv"] !== "Ed25519") {
    throw new Error("bundle signing key is not an Ed25519 JWK");
  }
  const x = publicKey["x"];
  if (typeof x !== "string" || x.length === 0) {
    throw new Error("bundle signing key carries no public material");
  }
  let key: CryptoKey;
  try {
    key = await crypto.subtle.importKey(
      "jwk",
      { kty: "OKP", crv: "Ed25519", x, ext: true },
      { name: "Ed25519" },
      false,
      ["verify"],
    );
  } catch (error) {
    throw new Error(
      `cannot verify bundle signatures on this platform: ${error instanceof Error ? error.message : String(error)}`,
    );
  }
  const binary = atob(signatureBase64);
  const signature = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index += 1) {
    signature[index] = binary.charCodeAt(index);
  }
  const valid = await crypto.subtle.verify(
    { name: "Ed25519" },
    key,
    signature as Uint8Array<ArrayBuffer>,
    data as Uint8Array<ArrayBuffer>,
  );
  if (!valid) {
    throw new Error("bundle signature verification failed");
  }
}

/** One runtime module that failed to load (visible, logged, never fatal). */
export interface RuntimeModuleFailure {
  module: string;
  version: string;
  reason: string;
}

/** Collaborators the shell injects (fetching, importing, versions). */
export interface RuntimeLoaderDeps {
  /** Raw bytes of the bundle entry, fetched with the tenant session. */
  fetchBundleSource: (info: RuntimeModuleInfo) => Promise<Uint8Array>;
  /**
   * Import verified source as an ES module. The shell implements this
   * with a blob URL so the SRI check happens *before* executing; tests
   * inject a fake.
   */
  importBundle: (info: RuntimeModuleInfo, source: Uint8Array) => Promise<unknown>;
  /** Shared-dependency versions the shell serves (import map). */
  sharedVersions: Readonly<Record<string, string>>;
  /** Registry to register verified modules with. */
  registry?: FrontendRegistry;
  /**
   * Wrap a verified module before registration — the shell wraps route
   * and slot components in an error boundary so a crashing runtime
   * module disables itself instead of breaking the shell.
   */
  wrapModule?: (mod: FrontendModule) => FrontendModule;
}

/**
 * Load verified runtime modules in dependency order.
 *
 * Every module is isolated: a failing or incompatible bundle records a
 * `{module, reason}` failure and never breaks the shell or the modules
 * around it. A runtime bundle strictly newer than a bundled module
 * replaces it (the registry entry is swapped); anything else loads once.
 */
export async function loadRuntimeModules(
  infos: readonly RuntimeModuleInfo[],
  bundled: readonly BundledModuleVersion[],
  signing: RuntimeSigning,
  deps: RuntimeLoaderDeps,
): Promise<{ loaded: RuntimeModuleInfo[]; failures: RuntimeModuleFailure[] }> {
  const registry = deps.registry ?? new FrontendRegistry();
  // A module shadowed by a same-or-newer bundled module loads once (the
  // build wins): not an error, so skips stay silent by design.
  const { toLoad } = selectRuntimeModules(bundled, infos);
  const ordered = orderRuntimeModules(
    toLoad,
    bundled.map((mod) => mod.name),
  );
  const loaded: RuntimeModuleInfo[] = [];
  const problems: RuntimeModuleFailure[] = [];
  for (const missing of ordered.missing) {
    problems.push({
      module: missing.module,
      version: toLoad.find((info) => info.module === missing.module)?.version ?? "",
      reason: `needs module(s) not present in this build: ${missing.missing}`,
    });
  }
  for (const info of ordered.ordered) {
    const incompatible = checkSharedRanges(info.shared, deps.sharedVersions);
    if (incompatible.length > 0) {
      problems.push({
        module: info.module,
        version: info.version,
        reason: `incompatible shared dependencies: ${incompatible.join("; ")}`,
      });
      continue;
    }
    let source: Uint8Array;
    try {
      source = await deps.fetchBundleSource(info);
    } catch (error) {
      problems.push({
        module: info.module,
        version: info.version,
        reason: `could not fetch the bundle: ${error instanceof Error ? error.message : String(error)}`,
      });
      continue;
    }
    try {
      await verifySriBytes(source, info.integrity);
    } catch (error) {
      problems.push({
        module: info.module,
        version: info.version,
        reason: error instanceof Error ? error.message : String(error),
      });
      continue;
    }
    // Signatures (§9.15): the hosted service requires them; self-hosted
    // trusts installed bundles but still verifies a present signature.
    // Bundle.json carries the signature; the loader receives it through
    // the import (the default export may carry `signature`).
    try {
      await verifyBundleSignature(source, info, signing);
    } catch (error) {
      problems.push({
        module: info.module,
        version: info.version,
        reason: error instanceof Error ? error.message : String(error),
      });
      continue;
    }
    let exported: unknown;
    try {
      exported = await deps.importBundle(info, source);
    } catch (error) {
      problems.push({
        module: info.module,
        version: info.version,
        reason: `could not import the bundle: ${error instanceof Error ? error.message : String(error)}`,
      });
      continue;
    }
    const moduleDef = (exported as { default?: unknown }).default ?? exported;
    const problem = validateRuntimeModule(moduleDef, info);
    if (problem !== null) {
      problems.push(problem);
      continue;
    }
    const def = (deps.wrapModule?.(moduleDef as FrontendModule) ?? moduleDef) as FrontendModule;
    try {
      // The runtime bundle wins only when strictly newer (see
      // `selectRuntimeModules`); anything already registered otherwise
      // stays, and the duplicate registration below reports it.
      const built = bundled.find((mod) => mod.name === def.name)?.version ?? "";
      if (registry.hasModule(def.name) && compareVersions(info.version, built) > 0) {
        registry.unregisterModule(def.name);
      }
      registry.registerModule(def);
    } catch (error) {
      problems.push({
        module: info.module,
        version: info.version,
        reason: `could not register the bundle: ${error instanceof Error ? error.message : String(error)}`,
      });
      continue;
    }
    loaded.push(info);
  }
  return { loaded, failures: problems };
}

function validateRuntimeModule(def: unknown, info: RuntimeModuleInfo): RuntimeModuleFailure | null {
  if (typeof def !== "object" || def === null) {
    return {
      module: info.module,
      version: info.version,
      reason: "the bundle does not export a frontend module definition",
    };
  }
  const name = (def as { name?: unknown }).name;
  if (name !== info.module) {
    return {
      module: info.module,
      version: info.version,
      reason: `the bundle registers as ${JSON.stringify(name)}, not ${JSON.stringify(info.module)}`,
    };
  }
  return null;
}

/**
 * Check the bundle signature against the deployment trust config.
 *
 * The signature travels beside the serving URL in the tenant list
 * (signed over the raw entry bytes at publish time); the list also
 * tells the loader whether signatures are required and which key to
 * verify against. Self-hosted without a configured key trusts
 * installed bundles: no signature, no check.
 */
export async function verifyBundleSignature(
  source: Uint8Array,
  info: RuntimeModuleInfo,
  signing: RuntimeSigning,
): Promise<void> {
  const signature = info.signature;
  if (signature === null) {
    if (signing.required) {
      throw new Error(`bundle signatures are required but ${info.module} carries none`);
    }
    return;
  }
  if (signing.public_key === null) {
    throw new Error(
      `bundle ${info.module} is signed but no public key is configured (set JUSTERP_FRONTEND_SIGNING_PUBLIC_KEY)`,
    );
  }
  await verifySignature(source, signature.value, signing.public_key);
}
