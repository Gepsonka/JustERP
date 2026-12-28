/** The inbox and the bell in Hungarian (#642). */
import { I18nProvider, useFeatureStore, useSessionStore } from "@justerp/engine";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import type { JSX } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { NotificationsBell } from "../src/NotificationsBell.js";
import { NotificationsPage } from "../src/NotificationsPage.js";
// Registers the module's texts, as the app does.
import "../src/index.js";

const NOTICE = {
  id: "n1",
  subject: "Kész a kimutatás",
  body_text: "A fájl elkészült.",
  link_entity: null,
  link_id: null,
  link_page: null,
  read_at: null,
  created_at: "2026-05-04T12:00:00Z",
  emptied_at: null,
};

beforeEach(() => {
  useSessionStore.setState({ tenantId: "tenant-1", accessToken: "test" });
  useFeatureStore.setState({ availableIds: ["notifications.inbox"] });
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string) => {
      const body = url.includes("unread")
        ? { count: 1, newest_id: "n1" }
        : url.includes("preference")
          ? { email_enabled: true }
          : { items: [NOTICE], next_cursor: "older" };
      return Promise.resolve(new Response(JSON.stringify(body)));
    }),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function show(screenUnderTest: JSX.Element): void {
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <MemoryRouter>
        <I18nProvider initialLanguage="hu">{screenUnderTest}</I18nProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

it("has the inbox in Hungarian", async () => {
  show(<NotificationsPage />);
  expect(await screen.findByRole("heading", { name: "Értesítések" })).toBeInTheDocument();
  expect(await screen.findByText("Olvasatlan")).toBeInTheDocument();
  for (const name of [
    "Csak az olvasatlanok",
    "Mind megjelölése olvasottként",
    "Megjelölés olvasottként",
    "Törlés",
    "Régebbiek betöltése (egyszerre 20)",
  ]) {
    expect(screen.getByRole("button", { name })).toBeInTheDocument();
  }
  expect(
    await screen.findByRole("checkbox", {
      name: "Kérek e-mailt az említésekről és a változásokról",
    }),
  ).toBeInTheDocument();
});

it("names the bell in Hungarian", async () => {
  show(<NotificationsBell />);
  expect(
    await screen.findByRole("button", { name: "Értesítések, 1 olvasatlan" }),
  ).toBeInTheDocument();
});
