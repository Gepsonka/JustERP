/**
 * What the service worker may keep. An allow-list on purpose: a request is
 * only ever stored when its address proves it is one of the app's own build
 * files, so API answers, sign-in traffic, uploads and downloads can not end
 * up in a cache by accident.
 */

/** Every cache of this app starts with this, whatever the build. */
export const CACHE_PREFIX = "justerp-static-";

export const OFFLINE_PAGE = "/offline.html";

/**
 * Vite's output (`/assets/index-D5LYr9Bi.js`): the name carries a hash of
 * the content, so a stored copy can never be out of date.
 */
const HASHED_ASSET = /^\/assets\/[^/]+-[\w-]{8}\.[a-z0-9]+$/;

export function isCacheableRequest(request: Request, origin: string): boolean {
  if (request.method !== "GET") return false;
  if (request.headers.has("authorization") || request.headers.has("range")) return false;
  const url = new URL(request.url);
  return url.origin === origin && url.search === "" && HASHED_ASSET.test(url.pathname);
}

/**
 * Only a plain, complete file. A web server that answers a missing file with
 * the app's HTML page (single-page fallback) must not have that page stored
 * under a script's name.
 */
export function isStorableResponse(response: Response): boolean {
  if (response.status !== 200 || response.redirected || response.type !== "basic") return false;
  const type = response.headers.get("content-type") ?? "";
  const control = response.headers.get("cache-control") ?? "";
  return !type.includes("text/html") && !/no-store|private/.test(control);
}
