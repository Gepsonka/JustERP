/**
 * How a module's pages call their API (issue #468). The requests go through
 * the app's own API client, so the session's token, its renewal, sign-out and
 * a tenant switch work as on the app's pages. A bare `fetch` sends no token;
 * lint refuses it in `modules/<name>/frontend/src`.
 */
import { useEffect, useState } from "react";
import { createApiClient, moduleRouteError, type ApiClient } from "./api-client.js";
import { useSessionStore } from "./store/session.js";

type ModuleTransport = Pick<ApiClient, "sendModuleRequest">;

let transport: ModuleTransport | null = null;

/** The app shell hands over its client; without one (unit tests) there is no renewal. */
export function connectModuleRequests(client: ModuleTransport): void {
  transport = client;
}

/**
 * The response whatever its status, for a module that reads refusals itself.
 * `path` is on the app's own origin: the token goes nowhere else.
 */
export function sendModuleRequest(path: string, init?: RequestInit): Promise<Response> {
  transport ??= createApiClient({
    baseUrl: "",
    getToken: () => useSessionStore.getState().accessToken,
  });
  return transport.sendModuleRequest(path, init);
}

/** A successful response; a refusal throws `ApiError` with the server's detail. */
export async function fetchModuleRoute(path: string, init?: RequestInit): Promise<Response> {
  const response = await sendModuleRequest(path, init);
  if (!response.ok) throw await moduleRouteError(response);
  return response;
}

/** The JSON answer of a module route (`/api/v1/...`); `{}` when it sends none. */
export async function callModuleRoute<T = unknown>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetchModuleRoute(path, init);
  const body: unknown = await response.json().catch(() => null);
  return (typeof body === "object" && body !== null ? body : {}) as T;
}

/** A downloaded file: the bytes, the server's name for it and its type. */
export interface ModuleFile {
  blob: Blob;
  filename: string;
  contentType: string;
}

/** Read a successful response as a file (`Content-Disposition` names it). */
export async function readModuleFile(response: Response): Promise<ModuleFile> {
  const disposition = response.headers.get("content-disposition") ?? "";
  return {
    blob: await response.blob(),
    filename: /filename="([^"]+)"/.exec(disposition)?.[1] ?? "download",
    contentType: response.headers.get("content-type") ?? "application/octet-stream",
  };
}

/**
 * Let the browser save what `href` leads to. The storage names a linked file
 * itself, so `name` may be left out.
 */
export function saveLink(href: string, name?: string): void {
  const anchor = document.createElement("a");
  anchor.href = href;
  anchor.rel = "noopener";
  if (name !== undefined) anchor.download = name;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
}

/** Let the browser save `blob` as a file. */
export function saveFile(blob: Blob, name: string): void {
  const url = URL.createObjectURL(blob);
  saveLink(url, name);
  // Not at once: some browsers read the blob only after the click.
  setTimeout(() => URL.revokeObjectURL(url), 60_000);
}

/**
 * The query key of the page "My files". Invalidate it when a file was ordered
 * or a notice about one arrived, so that an open page shows it.
 */
export const MY_FILES_KEY = ["my-files"] as const;

type CallerRights = Record<string, boolean>;

/**
 * What the caller's roles may do with `entity`, `null` until the server has
 * answered and when they may not even read it.
 */
function useCallerRights(entity: string | null): CallerRights | null {
  const tenantId = useSessionStore((state) => state.tenantId);
  const question = entity === null ? null : `${tenantId ?? ""} ${entity}`;
  const [answer, setAnswer] = useState<{ question: string; rights: CallerRights } | null>(null);
  useEffect(() => {
    if (entity === null || question === null) return undefined;
    let current = true;
    void callModuleRoute<{ caller_rights?: CallerRights | null }>(`/api/v1/meta/${entity}`).then(
      (meta) => {
        if (current) setAnswer({ question, rights: meta.caller_rights ?? {} });
      },
      // Not readable for this caller: nothing to offer.
      () => undefined,
    );
    return () => {
      current = false;
    };
  }, [entity, question]);
  return answer !== null && answer.question === question ? answer.rights : null;
}

/**
 * Whether the caller's roles may create `entity`, for a button that one
 * module puts on another's page: that the page is open says nothing about
 * the entity the button writes. `false` until the server has answered, and
 * for `null` (no button to decide about). The route checks again itself.
 */
export function useMayCreate(entity: string | null): boolean {
  const rights = useCallerRights(entity);
  return rights !== null && rights.create !== false;
}

/** Whether the caller's roles may read `entity`, for a link to its page; as {@link useMayCreate}. */
export function useMayRead(entity: string | null): boolean {
  return useCallerRights(entity) !== null;
}
