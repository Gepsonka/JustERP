/**
 * Shared helpers for the live-stack pilot specs (issue #58).
 *
 * The specs drive the flows through the real UI (metadata-driven lists
 * and forms, stable `getByRole`/label selectors, no fixed sleeps) and
 * use the real HTTP API only for the steps that have no UI yet
 * (`submit`, `make-order`, `make-delivery`, `make-receipt`): the generic
 * form has no Submit/Cancel buttons and no module contributes the
 * conversion panels yet (reported as a follow-up). Auth tokens for the
 * API leg come from the Supabase Auth API, never from logs.
 */
import { expect, type APIRequestContext, type Page } from "@playwright/test";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const thisDir = dirname(fileURLToPath(import.meta.url));
const outFile = resolve(thisDir, "..", "test-results", "pilot-live.json");

export interface PilotSummary {
  skipped: boolean;
  slug?: string;
  users?: Record<string, string>;
  customer_id?: string;
  supplier_id?: string;
  item_a_id?: string;
  item_b_id?: string;
  warehouse_id?: string;
  password?: string;
}

export function readPilot(): PilotSummary {
  try {
    return JSON.parse(readFileSync(outFile, "utf8")) as PilotSummary;
  } catch {
    return { skipped: true };
  }
}

export function pilotEmail(pilot: PilotSummary, role: string): string {
  const email = pilot.users?.[role];
  if (typeof email !== "string" || email === "") throw new Error(`pilot user missing: ${role}`);
  return email;
}

export function pilotPassword(pilot: PilotSummary): string {
  if (process.env["PILOT_PASSWORD"] !== undefined && process.env["PILOT_PASSWORD"] !== "") {
    return process.env["PILOT_PASSWORD"];
  }
  if (pilot.password !== undefined && pilot.password !== "") return pilot.password;
  throw new Error("pilot password missing (set PILOT_PASSWORD)");
}

function stackEnv(name: string): string {
  const direct = process.env[name];
  if (direct !== undefined && direct !== "") return direct;
  // The global setup already loaded `.stack.env` into the server env;
  // the browser side needs the same values through Vite (`VITE_...`).
  if (name === "SUPABASE_URL") {
    const vite = process.env["VITE_SUPABASE_URL"];
    if (vite !== undefined && vite !== "") return vite;
  }
  if (name === "SUPABASE_ANON_KEY") {
    const vite = process.env["VITE_SUPABASE_ANON_KEY"];
    if (vite !== undefined && vite !== "") return vite;
  }
  return "";
}

/** Sign in through the real login form. */
export async function signIn(page: Page, email: string, password: string): Promise<void> {
  await page.goto("/login");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).not.toHaveURL(/\/login/);
}

/** Sign out through the user menu (isolates the second-user steps). */
export async function signOut(page: Page): Promise<void> {
  const menu = page.getByRole("button", { name: /user menu|account|profile/i });
  if ((await menu.count()) === 0) return;
  await menu.click();
  const signOut = page.getByRole("menuitem", { name: /sign out/i });
  if ((await signOut.count()) > 0) {
    await signOut.click();
    await expect(page).toHaveURL(/\/login/);
  }
}

/** Supabase Auth token for one pilot user (API leg only, never logged). */
export async function authToken(
  request: APIRequestContext,
  email: string,
  password: string,
): Promise<string> {
  const url = stackEnv("SUPABASE_URL");
  const anonKey = stackEnv("SUPABASE_ANON_KEY");
  if (url === "" || anonKey === "") throw new Error("Supabase stack env absent");
  const response = await request.post(`${url}/auth/v1/token?grant_type=password`, {
    headers: { apikey: anonKey, "Content-Type": "application/json" },
    data: { email, password },
  });
  if (!response.ok()) throw new Error(`auth token failed: ${response.status()}`);
  const body = (await response.json()) as { access_token?: string };
  if (typeof body.access_token !== "string" || body.access_token === "") {
    throw new Error("auth token missing access_token");
  }
  return body.access_token;
}

/** Authenticated API call against the live API (same origin proxy `/api`). */
export async function apiCall(
  request: APIRequestContext,
  token: string,
  method: "GET" | "POST" | "PATCH" | "DELETE",
  path: string,
  body?: Record<string, unknown>,
): Promise<{ status: number; json: unknown; text: string }> {
  const response = await request.fetch(path, {
    method,
    headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
    data: body,
  });
  const text = await response.text();
  let json: unknown = null;
  try {
    json = text === "" ? null : (JSON.parse(text) as unknown);
  } catch {
    json = null;
  }
  return { status: response.status(), json, text };
}

/** Unique run suffix so reruns never collide (one worker, shared DB). */
export function runId(): string {
  return `${Date.now().toString(36)}${Math.floor(Math.random() * 0xffff).toString(16)}`;
}
