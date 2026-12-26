/**
 * What the service worker may keep. An allow-list on purpose: a request is
 * only ever stored when its address proves it is one of the app's own build
 * files, so API answers, sign-in traffic, uploads and downloads can not end
 * up in a cache by accident.
 */

/** Every cache of this app starts with this, whatever the build. */
export const CACHE_PREFIX = "justerp-static-";

export const OFFLINE_PAGE = "/offline.html";

/** What a build file can be. Data formats are not on the list. */
const STATIC_TYPE = /^(?:text\/css|(?:text|application)\/javascript|font\/|image\/)/;

/**
 * `buildFiles` is the build's own list of its hashed files (`/assets/…`).
 * Their names carry a hash of the content, so a stored copy can never be out
 * of date, and no other file under that path is mistaken for one.
 */
export function isCacheableRequest(
  request: Request,
  origin: string,
  buildFiles: ReadonlySet<string>,
): boolean {
  if (request.method !== "GET") return false;
  if (request.headers.has("authorization") || request.headers.has("range")) return false;
  const url = new URL(request.url);
  return url.origin === origin && url.search === "" && buildFiles.has(url.pathname);
}

/** A page of the app itself; the API and the sign-in service answer for theirs. */
export function isAppNavigation(request: Request): boolean {
  return request.mode === "navigate" && !/^\/(?:api|auth)\//.test(new URL(request.url).pathname);
}

/**
 * Only a plain, complete file. A web server that answers a missing file with
 * the app's HTML page (single-page fallback) must not have that page stored
 * under a script's name.
 */
export function isStorableResponse(response: Response): boolean {
  if (response.status !== 200 || response.redirected || response.type !== "basic") return false;
  const type = (response.headers.get("content-type") ?? "").toLowerCase();
  const control = (response.headers.get("cache-control") ?? "").toLowerCase();
  return STATIC_TYPE.test(type) && !/no-store|private/.test(control);
}
