import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, describe, expect, it, vi } from "vitest";
import { server } from "../test/msw/server.js";
import { renderWithProviders } from "../test/render.js";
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
    record_type: "Widget",
    name: null,
    format: "csv",
    available_until: "2026-05-11T12:00:00Z",
    problem: null,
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
    expect(within(ready).getByRole("button", { name: "Download May sales" })).toBeEnabled();
    expect(within(ready).getByRole("button", { name: "Export May sales again" })).toBeEnabled();
    expect(waiting).toHaveTextContent("In progress");
    expect(within(waiting).queryByRole("button")).toBeNull();
    expect(failed).toHaveTextContent("You may not export widgets.");
    expect(within(failed).queryByRole("button", { name: /Download/ })).toBeNull();
    expect(within(failed).getByRole("button", { name: "Export Widget again" })).toBeEnabled();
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
    await user.click(await screen.findByRole("button", { name: "Download Widget" }));
    await waitFor(() => expect(saved).toEqual([{ href: "blob:http://x/1", name: "widgets.json" }]));
    await user.click(screen.getByRole("button", { name: "Download Stored" }));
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
    await user.click(await screen.findByRole("button", { name: "Download Widget" }));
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
        return new HttpResponse(null, { status: 204 });
      }),
    );
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime.bind(vi) });
    renderWithProviders(<MyFilesPage />);
    await user.click(await screen.findByRole("button", { name: "Export Widget again" }));
    expect(await screen.findByText("In progress")).toBeVisible();
    items[0] = file({ id: "f2" });
    await act(() => vi.advanceTimersByTimeAsync(5_000));
    await waitFor(() => expect(screen.queryByText("In progress")).toBeNull());
    const settled = asked;
    await act(() => vi.advanceTimersByTimeAsync(30_000));
    expect(asked).toBe(settled);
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
    await user.click(await screen.findByRole("button", { name: "Export Widget again" }));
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
