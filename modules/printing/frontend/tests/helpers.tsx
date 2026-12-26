import { I18nProvider } from "@justerp/engine";
import { act, render, screen } from "@testing-library/react";
import type { ReactElement } from "react";
import { vi } from "vitest";
// Registers the module's catalogs: the tests read the real texts.
import "../src/index.js";

export function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

/** Answer every request with `answer(url)`; the asked URLs are returned. */
export function mockApi(answer: (url: string) => Response): string[] {
  const asked: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      asked.push(url);
      return answer(url);
    }),
  );
  return asked;
}

/** Render with translations and wait until the button is there. */
export async function renderButton(
  element: ReactElement,
  name: string,
  language = "en",
): Promise<HTMLElement> {
  render(<I18nProvider initialLanguage={language}>{element}</I18nProvider>);
  return screen.findByRole("button", { name });
}

/** Let `seconds` of fake time pass, one poll after the other. */
export async function pass(seconds: number): Promise<void> {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(seconds * 1000);
  });
}
