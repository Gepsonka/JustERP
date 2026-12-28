/** A notice about a finished file makes an open page "My files" read its list again. */
import { I18nProvider, MY_FILES_KEY, useFeatureStore, useSessionStore } from "@justerp/engine";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { UNREAD_POLL_MS } from "../src/notifications.js";
import { NotificationsBell } from "../src/NotificationsBell.js";
// Registers the module's texts, as the app does.
import "../src/index.js";

const NOTICE = {
  id: "n1",
  subject: "Your report is ready",
  body_text: "The CSV file is finished.",
  link_entity: null,
  link_id: null,
  link_page: "/app/files",
  read_at: null,
  created_at: "2026-05-04T12:00:00Z",
  emptied_at: null as string | null,
};

let count = 0;
let notice = NOTICE;
let newest: string | null = null;

beforeEach(() => {
  count = 1;
  notice = NOTICE;
  newest = "n1";
  useSessionStore.setState({ tenantId: "tenant-1", accessToken: "test" });
  useFeatureStore.setState({ availableIds: ["notifications.inbox"] });
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string) =>
      Promise.resolve(
        new Response(
          JSON.stringify(
            url.includes("unread")
              ? { count, newest_id: newest }
              : { items: [notice], next_cursor: null },
          ),
        ),
      ),
    ),
  );
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

/** The bell beside a list of files that was just read; returns whether that is out of date. */
function showBell(): () => boolean | undefined {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  client.setQueryData(MY_FILES_KEY, { pages: [] });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/app/files"]}>
        <I18nProvider>
          <NotificationsBell />
        </I18nProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return () => client.getQueryState(MY_FILES_KEY)?.isInvalidated;
}

it("reads the files again when a notice arrives, not when one was read", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const outdated = showBell();
  await screen.findByRole("button", { name: "Notifications, 1 unread" });
  count = 0;
  await act(() => vi.advanceTimersByTimeAsync(UNREAD_POLL_MS));
  await screen.findByRole("button", { name: "Notifications" });
  expect(outdated()).toBe(false);
  count = 1;
  newest = "n2";
  await act(() => vi.advanceTimersByTimeAsync(UNREAD_POLL_MS));
  await screen.findByRole("button", { name: "Notifications, 1 unread" });
  await waitFor(() => expect(outdated()).toBe(true));
});

it.each([
  ["another one was read meanwhile", "n1"],
  ["it is the first one", null],
])("notices a new notice when %s", async (_, first) => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  newest = first;
  const outdated = showBell();
  await screen.findByRole("button", { name: "Notifications, 1 unread" });
  await act(() => vi.advanceTimersByTimeAsync(UNREAD_POLL_MS));
  expect(outdated()).toBe(false);
  newest = "n2"; // the count is still 1
  await act(() => vi.advanceTimersByTimeAsync(UNREAD_POLL_MS));
  await waitFor(() => expect(outdated()).toBe(true));
});

it("reads the files again when somebody follows a notice to the page they are on", async () => {
  const outdated = showBell();
  await userEvent.click(await screen.findByRole("button", { name: "Notifications, 1 unread" }));
  expect(outdated()).toBe(false);
  await userEvent.click(await screen.findByRole("menuitem", { name: /Your report is ready/ }));
  await waitFor(() => expect(outdated()).toBe(true));
});

it("says so when the texts of a notice are gone", async () => {
  notice = { ...NOTICE, subject: "", body_text: "", emptied_at: "2026-05-05T12:00:00Z" };
  showBell();
  await userEvent.click(await screen.findByRole("button", { name: "Notifications, 1 unread" }));
  await screen.findByRole("menuitem", { name: /The content was removed/ });
});
