/** A fake label API and a page to render in. */
import { I18nProvider, hasUnsavedChanges, useFeatureStore } from "@justerp/engine";
import { COMPACT_QUERY } from "@justerp/ui";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import type { ReactNode } from "react";
import {
  Outlet,
  RouterProvider,
  createMemoryRouter,
  useBlocker,
  useLocation,
} from "react-router-dom";
import { vi } from "vitest";
import "../src/index.js";

export interface Call {
  method: string;
  path: string;
  body: Record<string, unknown>;
}

type Answer = unknown;
/** `"METHOD /path"` (without query) -> body, or a function of the call (or a promise). */
export type Api = Record<string, Answer>;

export class Refusal {
  constructor(
    readonly status: number,
    readonly detail: string,
    readonly details: Record<string, unknown> = {},
  ) {}
}

/** Answer `fetch` from `api`; returns the calls made. */
export function serve(api: Api): Call[] {
  const calls: Call[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const path = url.split("?")[0] ?? url;
      const call: Call = {
        method: init?.method ?? "GET",
        path: url,
        body: typeof init?.body === "string" ? JSON.parse(init.body) : {},
      };
      calls.push(call);
      const known = api[`${call.method} ${path}`];
      const answer: unknown =
        typeof known === "function" ? await (known as (call: Call) => unknown)(call) : known;
      const refused = answer === undefined ? new Refusal(404, `no ${call.method} ${path}`) : answer;
      if (refused instanceof Refusal) {
        return new Response(
          JSON.stringify({ title: "Refused", detail: refused.detail, details: refused.details }),
          {
            status: refused.status,
          },
        );
      }
      return new Response(JSON.stringify(answer), { status: 200 });
    }),
  );
  return calls;
}

export function features(...ids: string[]): void {
  useFeatureStore.setState({ availableIds: ids });
}

/** A phone for the parts that pick their layout in JavaScript; undone by `unstubAllGlobals`. */
export function phone(): void {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: query === COMPACT_QUERY,
    media: query,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
  }));
}

/** The app around a page: it holds a navigation back while input is unsaved. */
function Shell(): ReactNode {
  const held = useBlocker(hasUnsavedChanges).state === "blocked";
  return (
    <>
      <Outlet />
      <output aria-label="address">{useLocation().pathname}</output>
      {held ? <p>Leave without saving?</p> : null}
    </>
  );
}

export function show(ui: ReactNode, path = "/", route = "*", language = "en"): void {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const router = createMemoryRouter(
    [{ element: <Shell />, children: [{ path: route, element: ui }, { path: "*" }] }],
    { initialEntries: [path] },
  );
  render(
    <QueryClientProvider client={client}>
      <I18nProvider initialLanguage={language}>
        <RouterProvider router={router} />
      </I18nProvider>
    </QueryClientProvider>,
  );
}

export const ROLL = {
  id: "roll",
  title: "50 x 30 mm",
  kind: "roll",
  columns: 1,
  rows: 1,
  width_mm: "50.00",
  height_mm: "30.00",
  orientation: "portrait",
};
export const SHEET = {
  id: "sheet",
  title: "A4, 6 labels",
  kind: "sheet",
  columns: 2,
  rows: 3,
  width_mm: "70.00",
  height_mm: "37.00",
  orientation: "portrait",
};

export const PREVIEW = {
  image: "",
  width_mm: 50,
  height_mm: 30,
  issues: [],
  hidden: [],
  sample: false,
};

export const TEMPLATE = {
  key: "stock.item",
  title: { en: "Item label", hu: "Cikkcímke" },
  entity: "stock.Item",
  shipped: true,
  changed: false,
  disabled: false,
  per_row: false,
  problem: null,
  can_print: true,
};
