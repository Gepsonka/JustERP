import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { GET_BUILD_ID, SKIP_WAITING } from "./messages.js";

const ORIGIN = window.location.origin;
const ASSET = `${ORIGIN}/assets/index-D5LYr9Bi.js`;

type Handler = (event: never) => void;

const handlers = new Map<string, Handler>();
const stores = new Map<string, Map<string, Response>>();
const skipWaiting = vi.fn();
const network = vi.fn<(request: Request) => Promise<Response>>();

function cacheOf(name: string) {
  const files = stores.get(name) ?? new Map<string, Response>();
  stores.set(name, files);
  return {
    add: (request: Request) => {
      files.set(request.url, new Response("offline"));
      return Promise.resolve();
    },
    match: (request: Request | string) =>
      Promise.resolve(files.get(typeof request === "string" ? `${ORIGIN}${request}` : request.url)),
    put: (request: Request, response: Response) => {
      files.set(request.url, response);
      return Promise.resolve();
    },
  };
}

function answer(type: string, contentType: string): Response {
  const response = new Response("body", { headers: { "content-type": contentType } });
  Object.defineProperty(response, "type", { value: type });
  return response;
}

/** Fire a lifecycle event and wait for the work it announced. */
async function fire(type: "install" | "activate"): Promise<void> {
  const work: Promise<unknown>[] = [];
  handlers.get(type)?.({ waitUntil: (job: Promise<unknown>) => work.push(job) } as never);
  await Promise.all(work);
}

/** Ask for a file; undefined when the worker leaves the request alone. */
async function load(url: string, mode?: string): Promise<Response | undefined> {
  const request = new Request(url);
  if (mode !== undefined) Object.defineProperty(request, "mode", { value: mode });
  let response: Promise<Response> | undefined;
  handlers.get("fetch")?.({
    request,
    respondWith: (given: Promise<Response>) => (response = given),
  } as never);
  return response;
}

beforeEach(async () => {
  handlers.clear();
  stores.clear();
  skipWaiting.mockReset();
  network.mockReset();
  vi.stubGlobal("__BUILD_ID__", "build-2");
  vi.stubGlobal("__BUILD_FILES__", ["/assets/index-D5LYr9Bi.js"]);
  vi.stubGlobal("addEventListener", (type: string, handler: Handler) =>
    handlers.set(type, handler),
  );
  vi.stubGlobal("skipWaiting", skipWaiting);
  vi.stubGlobal("clients", { claim: () => Promise.resolve() });
  vi.stubGlobal("fetch", network);
  // jsdom resolves relative addresses only through `location`.
  const PlainRequest = Request;
  vi.stubGlobal(
    "Request",
    class extends PlainRequest {
      constructor(input: string | URL | Request, init?: RequestInit) {
        super(typeof input === "string" ? new URL(input, ORIGIN) : input, init);
      }
    },
  );
  vi.stubGlobal("caches", {
    open: (name: string) => Promise.resolve(cacheOf(name)),
    keys: () => Promise.resolve([...stores.keys()]),
    delete: (name: string) => Promise.resolve(stores.delete(name)),
  });
  vi.resetModules();
  await import("./sw.js");
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("service worker", () => {
  it("waits after installing, so an older open tab keeps its files", async () => {
    await fire("install");
    expect(skipWaiting).not.toHaveBeenCalled();

    handlers.get("message")?.({ data: SKIP_WAITING, ports: [] } as never);
    expect(skipWaiting).toHaveBeenCalledOnce();
  });

  it("tells the page which build it is", () => {
    const port = { postMessage: vi.fn() };
    handlers.get("message")?.({ data: GET_BUILD_ID, ports: [port] } as never);
    expect(port.postMessage).toHaveBeenCalledWith("build-2");
    expect(skipWaiting).not.toHaveBeenCalled();
  });

  it("drops the files of other builds, and only those, once it takes over", async () => {
    cacheOf("justerp-static-build-1");
    cacheOf("justerp-static-build-2");
    cacheOf("another-app");
    await fire("activate");
    expect([...stores.keys()]).toEqual(["justerp-static-build-2", "another-app"]);
  });

  it("answers a build file from the network once, then from its store", async () => {
    network.mockResolvedValue(answer("basic", "text/javascript"));
    await load(ASSET);
    await load(ASSET);
    expect(network).toHaveBeenCalledOnce();
  });

  it("passes on, but never stores, a page sent in place of a script", async () => {
    network.mockImplementation(() => Promise.resolve(answer("basic", "text/html")));
    expect(await load(ASSET)).toBeDefined();
    await load(ASSET);
    expect(network).toHaveBeenCalledTimes(2);
  });

  it("always asks the network for a page, and shows the offline page without one", async () => {
    await fire("install");
    network.mockResolvedValueOnce(new Response("fresh"));
    expect(await (await load(`${ORIGIN}/app/x`, "navigate"))?.text()).toBe("fresh");
    network.mockRejectedValueOnce(new TypeError("offline"));
    expect(await (await load(`${ORIGIN}/app/x`, "navigate"))?.text()).toBe("offline");
  });

  it.each(["/api/v1/me", "/auth/token", "/shared/justerp-ui-0.1.0.js", "/assets/notes.pdf"])(
    "stays out of %s",
    async (path) => {
      expect(await load(`${ORIGIN}${path}`)).toBeUndefined();
    },
  );

  it("stays out of pages the API and the sign-in service serve", async () => {
    expect(await load(`${ORIGIN}/api/v1/docs`, "navigate")).toBeUndefined();
    expect(await load(`${ORIGIN}/auth/verify`, "navigate")).toBeUndefined();
  });
});
