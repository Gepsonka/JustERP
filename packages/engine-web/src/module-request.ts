/**
 * How a module's pages call their API (issue #468). The requests go through
 * the app's own API client, so the session's token, its renewal, sign-out and
 * a tenant switch work as on the app's pages. A bare `fetch` sends no token;
 * lint refuses it in `modules/<name>/frontend/src`.
 */
import { useEffect, useState } from "react";
import {
  ApiError,
  createApiClient,
  moduleRouteError,
  readAnswer,
  type ApiClient,
} from "./api-client.js";
import { kernelText } from "./i18n/catalog.js";
import {
  isAnswerGone,
  isAnswerMissing,
  isRetryableConflict,
  recordOf,
  RepeatSafeWrite,
  WentThroughOutOfSight,
} from "./repeat-safe.js";
import { useSessionStore } from "./store/session.js";
import { useUiStore } from "./store/ui.js";
import type { RecordRef } from "./types.js";

type ModuleTransport = Pick<ApiClient, "sendModuleRequest">;

let transport: ModuleTransport | null = null;

/** The app shell hands over its client; without one (unit tests) there is no renewal. */
export function connectModuleRequests(client: ModuleTransport): void {
  transport = client;
}

let openRecord: ((record: RecordRef) => void) | null = null;

/** The app shell hands over how to open a record's page, with what is stored now. */
export function connectRecordPages(open: ((record: RecordRef) => void) | null): void {
  openRecord = open;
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
  const body = await readAnswer(await fetchModuleRoute(path, init));
  return (typeof body === "object" && body !== null ? body : {}) as T;
}

interface KeyedAnswer {
  body: unknown;
  /** An earlier request with this key did it; this one did nothing. */
  replayed: boolean;
}

/** By user and route, so that a dialog that was closed and opened again goes on. */
const openPosts = new Map<string, RepeatSafeWrite<string, KeyedAnswer>>();

async function postWithKey(path: string, body: string, key: string): Promise<KeyedAnswer> {
  const response = await fetchModuleRoute(path, {
    method: "POST",
    body,
    headers: { "Idempotency-Key": key },
  });
  return {
    body: (await response.json()) as unknown,
    replayed: response.headers.get("Idempotent-Replay") === "true",
  };
}

/**
 * What stands for an answer that is no longer kept. That of the generic route
 * is the record itself; only the module knows what its own routes answer.
 */
async function readCreated(path: string, record: RecordRef): Promise<KeyedAnswer> {
  if (path !== `/api/v1/resource/${record.entity}`) {
    throw new ApiError(410, "", { details: { records: [record] } });
  }
  const body = await callModuleRoute(`${path}/${encodeURIComponent(record.id)}`);
  return { body, replayed: true };
}

/**
 * `POST` to a module route that creates something, for a button that may be
 * pressed again after an error: it is created once. The route must declare
 * `@repeat_safe`; creating a record (`/api/v1/resource/...`) works as well.
 * After a lost answer the next press gets the answer of the first attempt, if
 * that had gone through, and a message says that nothing new was created: the
 * person may have changed the content since, or want a second one. If the API
 * no longer keeps that answer, the record is opened, and the error says so.
 */
export async function postOnce<T = unknown>(path: string, content: unknown): Promise<T> {
  const { userId, tenantId } = useSessionStore.getState();
  const place = `${userId ?? ""} ${tenantId ?? ""} ${path}`;
  const post =
    openPosts.get(place) ??
    new RepeatSafeWrite<string, KeyedAnswer>(
      (body, key) => postWithKey(path, body, key),
      (record) => readCreated(path, record),
    );
  openPosts.set(place, post);
  try {
    const { answer, earlier } = await post.run(JSON.stringify(content));
    openPosts.delete(place);
    if (answer.replayed) {
      useUiStore.getState().pushToast({
        title: await kernelText(earlier === null ? "write.already_done" : "write.earlier_done"),
        variant: "info",
        stays: true,
      });
    }
    return answer.body as T;
  } catch (caught) {
    // The person is told now: the next press is for another one.
    if (caught instanceof WentThroughOutOfSight) openPosts.delete(place);
    if (isAnswerGone(caught)) {
      openPosts.delete(place);
      throw await wentThrough(caught);
    }
    throw await explained(caught);
  }
}

/** Leads to what the first attempt made; the error is for the page that asked. */
async function wentThrough(gone: unknown): Promise<ApiError> {
  const title = await kernelText("write.answer_gone");
  const record = recordOf(gone);
  if (record !== null && openRecord !== null) {
    useUiStore.getState().pushToast({ title, variant: "info", stays: true });
    openRecord(record);
  }
  return new ApiError(410, title);
}

/** The error with a text for the person, where the server has none that helps. */
async function explained(caught: unknown): Promise<unknown> {
  if (isRetryableConflict(caught)) return new ApiError(409, await kernelText("write.collided"));
  if (!isAnswerMissing(caught)) return caught;
  const status = caught instanceof ApiError ? caught.status : 503;
  return new ApiError(status, await kernelText("write.unanswered"));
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

/** Whether the caller's roles may delete `entity`; as {@link useMayCreate}. */
export function useMayDelete(entity: string | null): boolean {
  return useCallerRights(entity)?.delete === true;
}

/** Whether the caller's roles may read `entity`, for a link to its page; as {@link useMayCreate}. */
export function useMayRead(entity: string | null): boolean {
  return useCallerRights(entity) !== null;
}
