/**
 * Service worker of the web app (issue #108), bundled into `/sw.js` by
 * `scripts/service-worker-plugin.ts` for production builds.
 *
 * - Pages always come from the network, so a deployment is live on the next
 *   load. Without a connection a static "you are offline" page answers.
 * - Content-hashed build files are kept after their first use.
 * - Nothing else is touched: such requests never pass through this worker.
 */
import {
  CACHE_PREFIX,
  isAppNavigation,
  isCacheableRequest,
  isStorableResponse,
  OFFLINE_PAGE,
} from "./cachePolicy.js";
import { GET_BUILD_ID, SKIP_WAITING } from "./messages.js";

/** Replaced at build time; changes with every build whose files differ. */
declare const __BUILD_ID__: string;
/** Replaced at build time: paths of the content-hashed files of this build. */
declare const __BUILD_FILES__: string[];

/** The parts of `ServiceWorkerGlobalScope` used here (the DOM library lacks them). */
interface WorkerEvent extends Event {
  waitUntil: (work: Promise<unknown>) => void;
}
interface WorkerFetchEvent extends WorkerEvent {
  readonly request: Request;
  respondWith: (response: Promise<Response>) => void;
}
interface WorkerScope {
  readonly location: Location;
  readonly clients: { claim: () => Promise<void> };
  skipWaiting: () => Promise<void>;
  addEventListener: ((
    type: "install" | "activate",
    listener: (event: WorkerEvent) => void,
  ) => void) &
    ((type: "fetch", listener: (event: WorkerFetchEvent) => void) => void) &
    ((type: "message", listener: (event: MessageEvent) => void) => void);
}

const scope = globalThis as unknown as WorkerScope;
const buildFiles = new Set(__BUILD_FILES__);
const cacheName = `${CACHE_PREFIX}${__BUILD_ID__}`;

async function offlinePage(): Promise<Response> {
  const cache = await caches.open(cacheName);
  return (await cache.match(OFFLINE_PAGE)) ?? Response.error();
}

async function fromCacheOrNetwork(request: Request): Promise<Response> {
  const cache = await caches.open(cacheName);
  const stored = await cache.match(request);
  if (stored !== undefined) return stored;
  const response = await fetch(request);
  if (isStorableResponse(response)) {
    // A full disk must not break loading the app.
    await cache.put(request, response.clone()).catch(() => undefined);
  }
  return response;
}

async function dropOtherBuilds(): Promise<void> {
  const names = await caches.keys();
  await Promise.all(
    names
      .filter((name) => name.startsWith(CACHE_PREFIX) && name !== cacheName)
      .map((name) => caches.delete(name)),
  );
}

scope.addEventListener("install", (event) => {
  event.waitUntil(
    caches
      .open(cacheName)
      .then((cache) => cache.add(new Request(OFFLINE_PAGE, { cache: "reload" }))),
  );
});

scope.addEventListener("activate", (event) => {
  event.waitUntil(dropOtherBuilds().then(() => scope.clients.claim()));
});

scope.addEventListener("fetch", (event) => {
  const { request } = event;
  if (isCacheableRequest(request, scope.location.origin, buildFiles)) {
    event.respondWith(fromCacheOrNetwork(request));
  } else if (isAppNavigation(request)) {
    event.respondWith(fetch(request).catch(offlinePage));
  }
});

scope.addEventListener("message", (event) => {
  if (event.data === SKIP_WAITING) void scope.skipWaiting();
  if (event.data === GET_BUILD_ID) event.ports[0]?.postMessage(__BUILD_ID__);
});
