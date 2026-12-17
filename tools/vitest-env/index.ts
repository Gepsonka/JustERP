/**
 * Vitest environment `justerp-jsdom`: Vitest's jsdom environment, adjusted so
 * the frontend tests run the same on every supported Node version.
 *
 * - Node's own `AbortController` / `AbortSignal` stay global. jsdom installs
 *   its own, and Node's `fetch` (undici, which MSW intercepts) rejects them:
 *   "RequestInit: Expected signal to be an instance of AbortSignal", so every
 *   request made with a signal failed.
 * - jsdom's `Blob` lacks `text()` and `arrayBuffer()`, which `Response#blob()`
 *   results need once Node's `fetch` builds them from the global `Blob`.
 *
 * Packages select it with `environment: "justerp-jsdom"` (or a
 * `@vitest-environment justerp-jsdom` docblock).
 */
import { builtinEnvironments, type Environment } from "vitest/environments";

function readBlob(blob: Blob, as: "text" | "arrayBuffer"): Promise<string | ArrayBuffer> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      resolve(reader.result as string | ArrayBuffer);
    };
    reader.onerror = () => {
      reject(reader.error ?? new Error("Blob read failed"));
    };
    if (as === "text") reader.readAsText(blob);
    else reader.readAsArrayBuffer(blob);
  });
}

function polyfillBlob(global: Record<string, unknown>): void {
  const BlobClass = global.Blob as typeof Blob | undefined;
  if (BlobClass === undefined) return;
  const proto = BlobClass.prototype as unknown as Record<string, unknown>;
  if (typeof proto.text !== "function") {
    proto.text = function text(this: Blob): Promise<string> {
      return readBlob(this, "text") as Promise<string>;
    };
  }
  if (typeof proto.arrayBuffer !== "function") {
    proto.arrayBuffer = function arrayBuffer(this: Blob): Promise<ArrayBuffer> {
      return readBlob(this, "arrayBuffer") as Promise<ArrayBuffer>;
    };
  }
}

const environment: Environment = {
  name: "justerp-jsdom",
  viteEnvironment: "client",
  async setup(global: Record<string, unknown>, options) {
    const node = { AbortController: global.AbortController, AbortSignal: global.AbortSignal };
    const jsdom = await builtinEnvironments.jsdom.setup(global, options);
    Object.assign(global, node);
    polyfillBlob(global);
    return jsdom;
  },
};

export default environment;
