import { I18nProvider, useFeatureStore } from "@justerp/engine";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen } from "@testing-library/react";
import type { ReactElement } from "react";
import { vi } from "vitest";
// Registers the module's catalogs: the tests read the real texts.
import "../src/index.js";

export const API = "/api/v1/m/printing";

export function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

/** One request as the server gets it. */
export interface Asked {
  method: string;
  url: string;
  body: unknown;
}

/** Answer every request with `answer(url)`; the requests are returned. */
export function mockApi(answer: (url: string, body: unknown) => Response): Asked[] {
  const asked: Asked[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const body: unknown = typeof init?.body === "string" ? JSON.parse(init.body) : null;
      asked.push({ method: init?.method ?? "GET", url, body });
      return answer(url, body);
    }),
  );
  return asked;
}

/** The features of the tenant; `printing.render` is there where PDFs can be made. */
export function features(...ids: string[]): void {
  useFeatureStore.setState({ availableIds: ids });
}

export function show(element: ReactElement, language = "en"): QueryClient {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <I18nProvider initialLanguage={language}>{element}</I18nProvider>
    </QueryClientProvider>,
  );
  return client;
}

/** Press a button while the clock is held. */
export async function press(name: string): Promise<void> {
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name }));
  });
}

/** Let `seconds` of fake time pass, one poll after the other. */
export async function pass(seconds: number): Promise<void> {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(seconds * 1000);
  });
}
