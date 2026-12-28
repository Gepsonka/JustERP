import { MY_FILES_KEY, setTimeZone } from "@justerp/engine";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, describe, expect, it, vi } from "vitest";
import { server } from "../test/msw/server.js";
import { renderWithProviders, testQueryClient } from "../test/render.js";
import type { MyFile, MyFilesPage as Page } from "./myFiles.js";
import { MyFilesPage } from "./MyFilesPage.js";

const PATH = "/api/v1/my-files";

function file(more: Partial<MyFile> = {}): MyFile {
  return {
    module: "sheets",
    id: "f1",
    made_at: "2026-05-04T12:00:00Z",
    kind: "List export",
    state: "ready",
    entity_key: "test.Widget",
    record_type: "Widget",
    document_id: null,
    name: null,
    format: "csv",
    available_until: "2026-05-11T12:00:00Z",
    problem: null,
    note: null,
    repeatable: true,
    ...more,
  };
}

function stubFiles(items: MyFile[], more: Partial<Page> = {}): void {
  server.use(
    http.get(PATH, () =>
      HttpResponse.json({ items, next_cursor: null, incomplete: false, ...more }),
    ),
  );
}

/** What the page hands the browser to save. */
function watchSaves(): { href: string; name: string }[] {
  const saved: { href: string; name: string }[] = [];
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
    this: HTMLAnchorElement,
  ) {
    saved.push({ href: this.href, name: this.download });
  });
  return saved;
}

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("MyFilesPage", () => {
  it("shows the times on the clock of the person", async () => {
    stubFiles([file()]);
    renderWithProviders(<MyFilesPage />);
    act(() => setTimeZone("Australia/Adelaide"));
    try {
      expect(await screen.findByText(/9:30\sPM/)).toHaveTextContent(/May 4, 2026, 9:30\sPM/);
    } finally {
      act(() => setTimeZone(null));
    }
  });

  it("shows what each file is and what can be done with it", async () => {
    stubFiles([
      file({ id: "f1", name: "May sales", kind: "Report", format: "xlsx" }),
      file({ id: "f2", state: "waiting", repeatable: false }),
      file({ id: "f3", state: "failed", problem: "You may not export widgets.", format: null }),
      file({ id: "f4", state: "expired", repeatable: false }),
    ]);
    renderWithProviders(<MyFilesPage />);
    const rows = await screen.findAllByRole("listitem");
    const [ready, waiting, failed, expired] = rows as [
      HTMLElement,
      HTMLElement,
      HTMLElement,
      HTMLElement,
    ];
    expect(ready).toHaveTextContent("May sales");
    expect(ready).toHaveTextContent("Report · Widget · XLSX");
    expect(ready).toHaveTextContent(/Made May 4, 2026.* · Available until May 11, 2026/);
    expect(
      within(ready).getByRole("button", { name: /^Download: May sales, May 4, 2026/ }),
    ).toBeEnabled();
    expect(
      within(ready).getByRole("button", { name: /^Export again: May sales, May 4/ }),
    ).toBeEnabled();
    expect(waiting).toHaveTextContent("In progress");
    expect(within(waiting).queryByRole("button")).toBeNull();
    expect(failed).toHaveTextContent("You may not export widgets.");
    expect(within(failed).queryByRole("button", { name: /Download/ })).toBeNull();
    expect(within(failed).getByRole("button", { name: /^Export again: Widget, / })).toBeEnabled();
    expect(expired).toHaveTextContent("Expired");
    expect(expired).not.toHaveTextContent("Available until");
    expect(within(expired).queryByRole("button")).toBeNull();
  });

  it("saves the file itself, or goes to where it is stored", async () => {
    stubFiles([file(), file({ id: "f2", name: "Stored" })]);
    server.use(
      http.get(`${PATH}/sheets/f1/download`, () =>
        HttpResponse.arrayBuffer(new TextEncoder().encode("{}").buffer, {
          headers: {
            "content-type": "application/json",
            "content-disposition": 'attachment; filename="widgets.json"',
          },
        }),
      ),
      http.get(`${PATH}/sheets/f2/download`, () =>
        HttpResponse.json({ url: "https://files.example/2" }),
      ),
    );
    vi.stubGlobal(
      "URL",
      class extends URL {
        static override createObjectURL = (): string => "blob:http://x/1";
      },
    );
    const saved = watchSaves();
    const user = userEvent.setup();
    renderWithProviders(<MyFilesPage />);
    await user.click(await screen.findByRole("button", { name: /^Download: Widget/ }));
    await waitFor(() => expect(saved).toEqual([{ href: "blob:http://x/1", name: "widgets.json" }]));
    await user.click(screen.getByRole("button", { name: /^Download: Stored/ }));
    await waitFor(() => expect(saved[1]).toEqual({ href: "https://files.example/2", name: "" }));
  });

  it("says when a file is gone and reads the list again", async () => {
    let state: MyFile["state"] = "ready";
    server.use(
      http.get(PATH, () =>
        HttpResponse.json({ items: [file({ state })], next_cursor: null, incomplete: false }),
      ),
      http.get(`${PATH}/sheets/f1/download`, () => {
        state = "expired";
        return HttpResponse.json({ title: "Not found", detail: "unknown f1" }, { status: 404 });
      }),
    );
    const user = userEvent.setup();
    renderWithProviders(<MyFilesPage />);
    await user.click(await screen.findByRole("button", { name: /^Download: Widget/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "This file is no longer available to you.",
    );
    expect(await screen.findByText("Expired")).toBeVisible();
  });

  it("exports again, follows the new file until it is ready, then stops asking", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const items = [file()];
    let asked = 0;
    server.use(
      http.get(PATH, () => {
        asked += 1;
        return HttpResponse.json({ items, next_cursor: null, incomplete: false });
      }),
      http.post(`${PATH}/sheets/f1/repeat`, () => {
        items.unshift(file({ id: "f2", state: "waiting", repeatable: false }));
        // As the API sends it: JSON by its type, and no body.
        const headers = { "content-type": "application/json" };
        return new HttpResponse(null, { status: 204, headers });
      }),
    );
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime.bind(vi) });
    renderWithProviders(<MyFilesPage />);
    await user.click(await screen.findByRole("button", { name: /^Export again: Widget/ }));
    expect(await screen.findByText("In progress")).toBeVisible();
    expect(screen.queryByRole("alert")).toBeNull();
    items[0] = file({ id: "f2" });
    await act(() => vi.advanceTimersByTimeAsync(5_000));
    await waitFor(() => expect(screen.queryByText("In progress")).toBeNull());
    const settled = asked;
    await act(() => vi.advanceTimersByTimeAsync(30_000));
    expect(asked).toBe(settled);
  });

  it.each([
    ["a broken connection", () => HttpResponse.error()],
    ["a gateway that gave up", () => new HttpResponse("<html>", { status: 504 })],
  ])("does not say that nothing happened after %s", async (_what, lost) => {
    const items = [file()];
    server.use(
      http.get(PATH, () => HttpResponse.json({ items, next_cursor: null, incomplete: false })),
      http.post(`${PATH}/sheets/f1/repeat`, () => {
        items.unshift(file({ id: "f2", state: "waiting", repeatable: false }));
        return lost();
      }),
    );
    const user = userEvent.setup();
    renderWithProviders(<MyFilesPage />);
    await user.click(await screen.findByRole("button", { name: /^Export again: Widget/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /it is not known whether a new export has started/,
    );
    // It had started, and the list shows it.
    expect(await screen.findByText("In progress")).toBeVisible();
  });

  it.each([
    ["half an answer", '{"url": "https://fil'],
    ["the page of a gateway", "<html>"],
    ["an answer without a link", "{}"],
  ])("saves nothing when %s comes for a download", async (_what, body) => {
    const saved = watchSaves();
    stubFiles([file()]);
    server.use(
      http.get(
        `${PATH}/sheets/f1/download`,
        () => new HttpResponse(body, { headers: { "content-type": "application/json" } }),
      ),
    );
    const user = userEvent.setup();
    renderWithProviders(<MyFilesPage />);
    await user.click(await screen.findByRole("button", { name: /^Download: Widget/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "The server's answer did not arrive. Try again.",
    );
    expect(saved).toEqual([]);
  });

  it("shows why an export cannot be repeated", async () => {
    stubFiles([file()]);
    server.use(
      http.post(`${PATH}/sheets/f1/repeat`, () =>
        HttpResponse.json({ title: "Forbidden", detail: "You may not export." }, { status: 403 }),
      ),
    );
    const user = userEvent.setup();
    renderWithProviders(<MyFilesPage />);
    await user.click(await screen.findByRole("button", { name: /^Export again: Widget/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("You may not export.");
  });

  it("loads older files where the list ended", async () => {
    server.use(
      http.get(PATH, ({ request }) => {
        const older = new URL(request.url).searchParams.get("cursor") === "a+b=";
        return HttpResponse.json({
          items: [older ? file({ id: "f2", name: "Older" }) : file({ name: "Newer" })],
          next_cursor: older ? null : "a+b=",
          incomplete: older,
        });
      }),
    );
    const user = userEvent.setup();
    renderWithProviders(<MyFilesPage />);
    await user.click(await screen.findByRole("button", { name: "Load older" }));
    expect(await screen.findByText("Older")).toBeVisible();
    expect(screen.getByText("Newer")).toBeVisible();
    expect(screen.getByRole("status")).toHaveTextContent("Some files could not be loaded");
    expect(screen.queryByRole("button", { name: "Load older" })).toBeNull();
  });

  it("moves the focus to the first older file, and keeps it on what was pressed", async () => {
    server.use(
      http.get(PATH, ({ request }) => {
        const older = new URL(request.url).searchParams.has("cursor");
        const items = older ? [file({ id: "f2", name: "Older" })] : [file({ name: "Newer" })];
        return HttpResponse.json({ items, next_cursor: older ? null : "x", incomplete: false });
      }),
      http.post(`${PATH}/sheets/f1/repeat`, () => new HttpResponse(null, { status: 204 })),
    );
    const user = userEvent.setup();
    renderWithProviders(<MyFilesPage />);
    const again = await screen.findByRole("button", { name: /^Export again: Newer/ });
    await user.click(again);
    await waitFor(() => expect(again).toHaveAttribute("aria-disabled", "false"));
    expect(again).toHaveFocus();
    await user.click(screen.getByRole("button", { name: "Load older" }));
    await waitFor(() => expect(screen.getAllByRole("listitem")[1]).toHaveFocus());
    expect(screen.getAllByRole("listitem")[1]).toHaveTextContent("Older");
  });

  it("leaves the focus alone when a new file moves the others down", async () => {
    const client = testQueryClient();
    const newest = [file({ name: "Newer" })];
    server.use(
      http.get(PATH, ({ request }) => {
        const older = new URL(request.url).searchParams.has("cursor");
        const items = older ? [file({ id: "f2", name: "Older" })] : newest;
        return HttpResponse.json({ items, next_cursor: older ? null : "x", incomplete: false });
      }),
    );
    const user = userEvent.setup();
    renderWithProviders(<MyFilesPage />, { queryClient: client });
    await user.click(await screen.findByRole("button", { name: "Load older" }));
    await waitFor(() => expect(screen.getAllByRole("listitem")[1]).toHaveFocus());
    const button = screen.getByRole("button", { name: /^Download: Older/ });
    button.focus();
    newest.unshift(file({ id: "f3", name: "Newest" }));
    await act(() => client.invalidateQueries({ queryKey: MY_FILES_KEY }));
    expect(await screen.findByText("Newest")).toBeVisible();
    expect(button).toHaveFocus();
  });

  it("names each button by its own words, its file and the time, in Hungarian too", async () => {
    stubFiles([file({ id: "f1" }), file({ id: "f2", made_at: "2026-05-04T12:00:00Z" })]);
    renderWithProviders(<MyFilesPage />, { language: "hu" });
    await screen.findByRole("button", { name: /^Letöltés: Widget, 2026\. máj\. 4\. .* \(1\)$/ });
    const buttons = screen.getAllByRole("button");
    const names = buttons.map((button) => button.getAttribute("aria-label") ?? "");
    expect(new Set(names).size).toBe(4);
    for (const [index, button] of buttons.entries()) {
      expect(names[index]?.startsWith(button.textContent)).toBe(true);
    }
  });

  it("says aloud when a file is ready or has failed", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const items = [
      file({ id: "f1", name: "May", state: "waiting" }),
      file({ id: "f2", name: "June", state: "waiting" }),
      file({ id: "f3", name: "July" }),
    ];
    server.use(
      http.get(PATH, () => HttpResponse.json({ items, next_cursor: null, incomplete: false })),
    );
    const { container } = renderWithProviders(<MyFilesPage />);
    await screen.findAllByText("In progress");
    const news = container.querySelector("[aria-live=polite]");
    expect(news).toBeEmptyDOMElement();
    items[0] = file({ id: "f1", name: "May" });
    items[1] = file({ id: "f2", name: "June", state: "failed" });
    await act(() => vi.advanceTimersByTimeAsync(5_000));
    await waitFor(() =>
      expect(news).toHaveTextContent(/^May is ready\. June could not be made\.$/),
    );
  });

  it("reads the list again on every visit, however short ago the last one was", async () => {
    const client = testQueryClient();
    client.setDefaultOptions({ queries: { staleTime: 30_000, retry: false } });
    stubFiles([]);
    const first = renderWithProviders(<MyFilesPage />, { queryClient: client });
    await screen.findByText(/^No files yet\./);
    first.unmount();
    stubFiles([file({ name: "Just made" })]);
    renderWithProviders(<MyFilesPage />, { queryClient: client });
    expect(await screen.findByText("Just made")).toBeVisible();
  });

  it("shows a file that somebody ordered or was told about while the page is open", async () => {
    const client = testQueryClient();
    stubFiles([]);
    renderWithProviders(<MyFilesPage />, { queryClient: client });
    await screen.findByText(/^No files yet\./);
    stubFiles([file({ name: "Just made" })]);
    await act(() => client.invalidateQueries({ queryKey: MY_FILES_KEY }));
    expect(await screen.findByText("Just made")).toBeVisible();
  });

  it("says that a file was cut off, and where a failed print can be made again", async () => {
    stubFiles([
      file({ id: "f1", note: "It has 5,000 of 7,000 records." }),
      file({ id: "f2", name: "SO-1", state: "failed", repeatable: false, document_id: "d1" }),
      file({ id: "f3", state: "failed", repeatable: false }),
      file({ id: "f4", state: "failed", repeatable: false, entity_key: null, record_type: null }),
      file({ id: "f5", state: "failed" }),
    ]);
    renderWithProviders(<MyFilesPage />);
    expect(await screen.findByText("It has 5,000 of 7,000 records.")).toBeVisible();
    expect(
      screen.getAllByRole("link").map((link) => [link.textContent, link.getAttribute("href")]),
    ).toEqual([
      ["Open record", "/app/test.Widget/d1"],
      ["Open list", "/app/test.Widget"],
    ]);
  });

  it("tells a file the storage lost from one that is no longer the person's", async () => {
    stubFiles([file()]);
    server.use(
      http.get(`${PATH}/sheets/f1/download`, () =>
        HttpResponse.json(
          { detail: "The file is not in the storage.", details: { reason: "file_missing" } },
          { status: 404 },
        ),
      ),
    );
    const user = userEvent.setup();
    renderWithProviders(<MyFilesPage />);
    await user.click(await screen.findByRole("button", { name: /^Download: Widget/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The file is not in the storage.");
  });

  it("explains an empty list, and offers to try again after a failure", async () => {
    server.use(http.get(PATH, () => HttpResponse.json({ title: "Boom" }, { status: 500 })));
    const user = userEvent.setup();
    renderWithProviders(<MyFilesPage />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Your files could not be loaded.");
    stubFiles([]);
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText(/^No files yet\./)).toBeVisible();
    expect(screen.queryByRole("alert")).toBeNull();
  });
});
