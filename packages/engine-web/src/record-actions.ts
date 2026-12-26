import { useCallback } from "react";
import type { SlotProps } from "./define-module.js";
import { useSessionStore } from "./store/session.js";

/**
 * Props the generic form passes to the `{entity}.form.actions` slot
 * (ARCHITECTURE.md §17.4): buttons that run a module's flow action
 * against the open document. The kernel renders the outlet in the
 * form's header actions row and knows nothing about the contributing
 * module: state and permission gating live in the slot component,
 * which returns `null` when the action does not apply.
 *
 * - `entity` / `documentId` identify the open document; both are set
 *   (the slot never renders for new or settings documents).
 * - `doc` is the last saved document (flat, as the generic read
 *   returns it); narrow it to the fields the action needs.
 * - `docstatus` is the engine-managed lifecycle state (`0` Draft,
 *   `1` Submitted, `2` Cancelled; `null` for non-submittable
 *   entities). `workflowState` is the approval-workflow state, when
 *   the entity runs one.
 * - `canWrite` is the owner-blind `write` grant from entity metadata
 *   (`caller_rights`); record rules and `if_owner` stay server-side,
 *   so the action still surfaces a 403 as an error.
 * - `reload` refetches the source document, so the form picks up what
 *   the action changed after the call succeeds.
 */
export interface RecordActionSlotProps extends SlotProps {
  entity?: string;
  documentId?: string;
  doc?: unknown;
  docstatus?: 0 | 1 | 2 | null;
  workflowState?: string | null;
  canWrite?: boolean;
  reload?: () => void;
}

/** Narrow `RecordActionSlotProps.doc` to a string field, else `null`. */
export function recordDocField(doc: unknown, field: string): string | null {
  if (typeof doc !== "object" || doc === null) return null;
  const value: unknown = (doc as Record<string, unknown>)[field];
  return typeof value === "string" ? value : null;
}

/** Narrow `RecordActionSlotProps.doc` to the child-table rows of `field`. */
export function recordDocLines(doc: unknown, field: string): Record<string, unknown>[] {
  if (typeof doc !== "object" || doc === null) return [];
  const value: unknown = (doc as Record<string, unknown>)[field];
  if (!Array.isArray(value)) return [];
  return value.filter(
    (row): row is Record<string, unknown> => typeof row === "object" && row !== null,
  );
}

/**
 * The server's own explanation (`detail`) from a problem JSON body: it is in
 * the reader's language and says what to do, where `title` may only name the
 * kind of error ("Invalid request"). Without it `title` or `message`, else the
 * fallback.
 */
export function problemMessage(body: Record<string, unknown>, fallback: string): string {
  for (const key of ["detail", "title", "message"]) {
    const value = body[key];
    if (typeof value === "string" && value.length > 0) return value;
  }
  return fallback;
}

async function parseJson(response: Response): Promise<Record<string, unknown>> {
  const body: unknown = await response.json().catch(() => null);
  return typeof body === "object" && body !== null ? (body as Record<string, unknown>) : {};
}

/**
 * Call a module route (`/api/v1/...`) with the caller's session, for
 * record-action slot components. Reads the access token from the
 * session store (like every other authenticated call), sends JSON, and
 * throws an `Error` carrying the server's explanation on failure
 * (400/403/404/409 all arrive with a human-readable message). The
 * caller decides what to show and when to `reload` the form.
 */
export async function callModuleRoute<T = unknown>(
  path: string,
  init?: Omit<RequestInit, "headers"> & { headers?: Record<string, string> },
): Promise<T> {
  const token = useSessionStore.getState().accessToken;
  const response = await fetch(path, {
    ...init,
    headers: {
      "content-type": "application/json",
      ...(init?.headers ?? {}),

      ...(token !== null && token.length > 0 ? { authorization: `Bearer ${token}` } : {}),
    },
  });
  const body = await parseJson(response);
  if (!response.ok) {
    throw new Error(problemMessage(body, `request failed: HTTP ${response.status}`));
  }
  return body as T;
}

/**
 * Stable `callModuleRoute` callback for slot components (re-created
 * only when the component re-renders for other reasons — the token is
 * read at call time, so the callback itself never goes stale).
 */
export function useModuleRoute(): <T = unknown>(
  path: string,
  init?: Omit<RequestInit, "headers"> & { headers?: Record<string, string> },
) => Promise<T> {
  return useCallback(
    <T = unknown>(
      path: string,
      init?: Omit<RequestInit, "headers"> & { headers?: Record<string, string> },
    ): Promise<T> => callModuleRoute<T>(path, init),
    [],
  );
}
