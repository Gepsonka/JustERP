/**
 * Page side of the service worker (issue #108): registers it, and tells the
 * shell when the server has a newer app than the one on screen.
 *
 * Pages always load from the network, so a tab that starts after a
 * deployment is already new and its worker may take over silently. Only a
 * tab that was open before the deployment is outdated: it asks the user,
 * because reloading by itself would lose unsaved input.
 */
import { CACHE_PREFIX, OFFLINE_PAGE } from "./cachePolicy.js";
import { GET_BUILD_ID, SKIP_WAITING } from "./messages.js";

const CHECK_INTERVAL_MS = 30 * 60 * 1000;
const REPLY_TIMEOUT_MS = 3000;

/** A newer app than this page is known, whether or not the notice is showing. */
let outdated = false;
let updateReady = false;
let waitingWorker: ServiceWorker | null = null;
const listeners = new Set<() => void>();

function announceUpdate(worker: ServiceWorker | null): void {
  outdated = true;
  waitingWorker = worker;
  updateReady = true;
  for (const listener of listeners) listener();
}

export function subscribeToUpdates(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function isUpdateReady(): boolean {
  return updateReady;
}

/** Hide the prompt until the next periodic check. */
export function postponeUpdate(): void {
  updateReady = false;
  for (const listener of listeners) listener();
}

/**
 * Switch to the new app: let its worker take over, then load the page again.
 * In this order, because a page load that is already under way keeps the old
 * worker busy and Chrome then leaves the new one waiting. The timeout covers
 * a worker that never answers; the page comes from the network either way.
 */
export function applyUpdate(): void {
  // Once: the browser may ask about unsaved input, and a second reload
  // would ask again after the user chose to stay.
  let reloaded = false;
  const reload = (): void => {
    if (reloaded) return;
    reloaded = true;
    window.location.reload();
  };
  if (waitingWorker === null) {
    reload();
    return;
  }
  navigator.serviceWorker.addEventListener("controllerchange", reload, { once: true });
  setTimeout(reload, REPLY_TIMEOUT_MS);
  waitingWorker.postMessage(SKIP_WAITING);
}

/** Build this page was served with (written into `index.html` by the build). */
function pageBuildId(): string | undefined {
  return document.querySelector<HTMLMetaElement>('meta[name="justerp-build"]')?.content;
}

function workerBuildId(worker: ServiceWorker): Promise<string | null> {
  return new Promise((resolve) => {
    const channel = new MessageChannel();
    const timer = setTimeout(() => resolve(null), REPLY_TIMEOUT_MS);
    channel.port1.onmessage = (event: MessageEvent) => {
      clearTimeout(timer);
      resolve(typeof event.data === "string" ? event.data : null);
    };
    worker.postMessage(GET_BUILD_ID, [channel.port2]);
  });
}

/** An installed worker of the page's own build takes over; a newer one asks first. */
async function onWaiting(worker: ServiceWorker): Promise<void> {
  if ((await workerBuildId(worker)) === pageBuildId()) worker.postMessage(SKIP_WAITING);
  else announceUpdate(worker);
}

function watch(registration: ServiceWorkerRegistration): void {
  if (registration.waiting !== null) void onWaiting(registration.waiting);
  registration.addEventListener("updatefound", () => {
    const worker = registration.installing;
    worker?.addEventListener("statechange", () => {
      // Without an active worker this is the first install: nothing to update.
      if (worker.state === "installed" && registration.active !== null) void onWaiting(worker);
    });
  });
}

/** Another tab switched to a new build: this one still runs the old one. */
async function onControllerChange(): Promise<void> {
  const worker = navigator.serviceWorker.controller;
  if (worker === null) return;
  const build = await workerBuildId(worker);
  if (build !== null && build !== pageBuildId()) announceUpdate(null);
}

export async function startServiceWorker(): Promise<void> {
  // Plain-HTTP deployments (other than localhost) have no service workers.
  if (!("serviceWorker" in navigator)) return;
  try {
    const registration = await navigator.serviceWorker.register("/sw.js", {
      updateViaCache: "none",
    });
    watch(registration);
    navigator.serviceWorker.addEventListener("controllerchange", () => void onControllerChange());
    const check = (): void => void registration.update().catch(() => undefined);
    setInterval(() => {
      // Also reminds a tab whose user chose "Later".
      if (registration.waiting !== null) void onWaiting(registration.waiting);
      else if (outdated) announceUpdate(null);
      check();
    }, CHECK_INTERVAL_MS);
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible") check();
    });
  } catch {
    // The app works without its worker (blocked storage, private browsing).
  }
}

/**
 * Drop the stored app files. They hold no user data, only which screens were
 * opened. The offline page stays: it is the same for everybody, and the
 * worker stores it only once, when it is installed.
 */
export async function clearStaticCaches(): Promise<void> {
  if (typeof caches === "undefined") return;
  try {
    const names = await caches.keys();
    await Promise.all(
      names
        .filter((name) => name.startsWith(CACHE_PREFIX))
        .map(async (name) => {
          const cache = await caches.open(name);
          const files = await cache.keys();
          await Promise.all(
            files
              .filter((file) => new URL(file.url).pathname !== OFFLINE_PAGE)
              .map((file) => cache.delete(file)),
          );
        }),
    );
  } catch {
    // Storage blocked: nothing was stored either.
  }
}
