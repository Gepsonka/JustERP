/**
 * Shared helpers for the live-stack pilot specs (issue #58).
 *
 * The specs drive the flows through the real UI (metadata-driven lists
 * and forms, stable `getByRole`/label selectors, no fixed sleeps) and
 * use the real HTTP API only for the steps that have no UI yet
 * (`make-order`, `make-delivery`, `make-receipt`): no module contributes
 * the conversion panels. Document submits go through the generic form's
 * own Submit button. Auth tokens for the API leg come from the Supabase
 * Auth API, never from logs.
 */
import { expect, type APIRequestContext, type Page } from "@playwright/test";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { stackEnv } from "./stack-env.js";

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

/** Live password: `process.env` only (global setup inherits it to workers); never on disk. */
export function pilotPassword(): string {
  if (process.env["PILOT_PASSWORD"] !== undefined && process.env["PILOT_PASSWORD"] !== "") {
    return process.env["PILOT_PASSWORD"];
  }
  throw new Error("pilot password missing (set PILOT_PASSWORD)");
}

/** Sign in through the real login form. */
export async function signIn(page: Page, email: string, password: string): Promise<void> {
  await page.goto("/login");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).not.toHaveURL(/\/login/);
}

/** Record id from the current form URL (`/app/{entity}/{id}`). */
export function recordIdFromUrl(url: string): string {
  const id = new URL(url).pathname.split("/").filter(Boolean).pop() ?? "";
  expect(id).not.toBe("");
  expect(id).not.toBe("new");
  return id;
}

/** Submit the open document through the generic form's Submit button. */
export async function submitThroughUi(page: Page): Promise<void> {
  await page.getByRole("button", { name: "Submit", exact: true }).first().click();
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("button", { name: "Submit", exact: true }).click();
  await expect(page.getByTitle("Document state: Submitted")).toBeVisible();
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
