/**
 * Reporting page tests (issue #53): list, builder, viewer and
 * dashboards render against a stubbed backend. Async catalog loading
 * uses findBy; the module index is imported for its catalog side
 * effect, like the real shell.
 */
import { I18nProvider, MY_FILES_KEY, setTimeZone } from "@justerp/engine";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Link, MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
// Side-effect import: registers the module catalog loaders, like the shell.
import "../src/index.js";
import { DashboardPage, DashboardsPage } from "../src/DashboardsPage.js";
import { ReportBuilderPage } from "../src/ReportBuilderPage.js";
import { ReportsPage } from "../src/ReportsPage.js";
import { ReportViewerPage } from "../src/ReportViewerPage.js";

const WIDGET_COLUMNS = [
  { name: "widget_name", label: "widget_name" },
  { name: "status", label: "status" },
];

const PAYLOAD = {
  entity: "test.Widget",
  columns: WIDGET_COLUMNS,
  rows: [{ widget_name: "Acme", status: "Active" }],
  truncated: false,
  total: 1,
};

function stubFetch(handler: (url: string, init?: RequestInit) => unknown): void {
  vi.stubGlobal(
    "fetch",
    vi.fn().mockImplementation((url: string, init?: RequestInit) => {
      const payload = handler(url, init);
      if (payload instanceof Error) return Promise.reject(payload);
      if (payload instanceof Response) return Promise.resolve(payload);
      const status = typeof payload === "number" ? payload : 200;
      const body = typeof payload === "number" ? {} : payload;
      return Promise.resolve(Response.json(body, { status }));
    }),
  );
}

function renderAt(path: string, element: React.ReactNode): ReturnType<typeof render> {
  return render(
    <I18nProvider initialLanguage="en">
      <MemoryRouter initialEntries={[path]}>{element}</MemoryRouter>
    </I18nProvider>,
  );
}

beforeEach(() => {
  vi.unstubAllGlobals();
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("ReportsPage", () => {
  it("lists saved reports and the query catalog", async () => {
    stubFetch((url) => {
      if (url.includes("/reports/query")) return { reports: [] };
      return { items: [{ id: "r1", title: "Widgets", kind: "builder", entity_key: "t.W" }] };
    });
    renderAt("/reporting", <ReportsPage />);
    expect(await screen.findByText("Widgets")).toBeInTheDocument();
  });
});

describe("ReportBuilderPage", () => {
  it("names the title field and the page, each by its own text", async () => {
    stubFetch(() => ({ items: [] }));
    renderAt("/reporting/builder", <ReportBuilderPage />);
    expect(await screen.findByRole("textbox", { name: "Report title" })).toBeInTheDocument();
    const heading = await screen.findByRole("heading", { level: 1 });
    expect(heading.id).toBe(heading.parentElement?.getAttribute("aria-labelledby"));
  });

  it("builds a filter row and previews through the run endpoint", async () => {
    const user = userEvent.setup();
    const posts: { url: string; body: unknown }[] = [];
    stubFetch((url, init) => {
      if (url.endsWith("/run/builder")) {
        // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
        posts.push({ url, body: JSON.parse((init?.body as string) ?? "{}") });
        return PAYLOAD;
      }
      return { items: [] };
    });
    renderAt("/reporting/builder", <ReportBuilderPage />);
    await user.type(await screen.findByLabelText("Entity"), "t99.Widget");
    await user.type(await screen.findByLabelText("Fields"), "widget_name");
    await user.click(await screen.findByRole("button", { name: "Add filter" }));
    await user.type(await screen.findByLabelText("Field"), "status");
    await user.type(await screen.findByLabelText("Value (comma-separated for in)"), "Active");
    await user.click(await screen.findByRole("button", { name: "Preview" }));
    await waitFor(() => expect(posts.length).toBeGreaterThan(0));
    // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
    const definition = (posts[0]?.body as { definition?: Record<string, unknown> })?.definition;
    expect(definition).toMatchObject({
      fields: ["widget_name"],
      filters: { field: "status", op: "=", value: "Active" },
    });
    // Nobody asked for a limit, so the file has all records.
    expect(definition).not.toHaveProperty("limit");
    expect(await screen.findByText("Acme")).toBeInTheDocument();
  });

  it("says which field a refused definition names", async () => {
    const user = userEvent.setup();
    const detail = "$.field: cannot follow dynamic_link 'about.title'";
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockImplementation(() =>
          Promise.resolve(
            new Response(
              JSON.stringify({ type: "validation_error", title: "Invalid request", detail }),
              { status: 400, headers: { "content-type": "application/json" } },
            ),
          ),
        ),
    );
    renderAt("/reporting/builder", <ReportBuilderPage />);
    await user.type(await screen.findByLabelText("Entity"), "t97.Visit");
    await user.type(await screen.findByLabelText("Fields"), "about.title");
    await user.click(await screen.findByRole("button", { name: "Preview" }));
    expect((await screen.findByRole("alert")).textContent).toBe(detail);
  });
});

/** The page of one query report; returns the app's query client. */
function showViewer(language = "en"): QueryClient {
  const client = new QueryClient();
  render(
    <QueryClientProvider client={client}>
      <I18nProvider initialLanguage={language}>
        <MemoryRouter initialEntries={["/reporting/query/t99.widgets"]}>
          <Routes>
            <Route path="/reporting/query/:key" element={<ReportViewerPage />} />
          </Routes>
        </MemoryRouter>
      </I18nProvider>
    </QueryClientProvider>,
  );
  return client;
}

describe("ReportViewerPage", () => {
  it("sends the moment a time means where the person is, and shows moments there", async () => {
    const sent: unknown[] = [];
    stubFetch((url, init) => {
      if (url.includes("/run/query/")) {
        sent.push((JSON.parse(init?.body as string) as { params: unknown }).params);
        return {
          ...PAYLOAD,
          rows: [{ widget_name: "2026-07-01T10:00:00+00:00", status: "2026-07-01" }],
        };
      }
      const parameters = [{ name: "since", type: "datetime", required: true }];
      return { reports: [{ key: "t99.widgets", title: "Widgets", parameters }] };
    });
    setTimeZone("Australia/Adelaide");
    try {
      showViewer();
      fireEvent.change(await screen.findByLabelText(/since/), {
        target: { value: "2026-07-01T10:00" },
      });
      await userEvent.click(await screen.findByRole("button", { name: "Run" }));
      await waitFor(() => expect(sent.at(-1)).toEqual({ since: "2026-07-01T00:30:00+00:00" }));
      expect(await screen.findByText(/7:30/)).toBeInTheDocument();
      // A day is a day everywhere.
      expect(screen.getByText("2026-07-01")).toBeInTheDocument();
    } finally {
      act(() => setTimeZone(null));
    }
  });

  it("says in Hungarian what is wrong with a parameter", async () => {
    const parameters = [{ name: "limit", type: "int", required: true }];
    stubFetch((url) =>
      url.includes("/run/query/")
        ? PAYLOAD
        : { reports: [{ key: "t99.widgets", title: "Widgets", parameters }] },
    );
    showViewer("hu");
    fireEvent.change(await screen.findByLabelText(/limit/), { target: { value: "1.5" } });
    await userEvent.click(await screen.findByRole("button", { name: "Futtatás" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "A(z) limit paraméternek egész számnak kell lennie",
    );
  });

  it("says that a file is gone instead of waiting for it", async () => {
    stubFetch((url) => {
      if (url.includes("/run/query/")) return { ...PAYLOAD, can_export: true };
      if (url.endsWith("/runs")) return { run_id: "run-1", status: "pending" };
      if (url.endsWith("/runs/run-1")) return { run_id: "run-1", status: "expired" };
      return { reports: [] };
    });
    const client = showViewer();
    client.setQueryData(MY_FILES_KEY, { pages: [] });
    await userEvent.click(await screen.findByRole("button", { name: "Export CSV" }));
    // The page "My files" has it from now on, as a file being made.
    await waitFor(() => expect(client.getQueryState(MY_FILES_KEY)?.isInvalidated).toBe(true));
    expect(
      await screen.findByText("This file is no longer available. Export again."),
    ).toBeInTheDocument();
  });

  it("says how much of a report is in its file", async () => {
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
    stubFetch((url) => {
      if (url.includes("/run/query/")) return { ...PAYLOAD, can_export: true };
      if (url.endsWith("/runs")) return { run_id: "run-1", status: "pending" };
      if (url.endsWith("/runs/run-1"))
        return { run_id: "run-1", status: "done", total_rows: 200, found_rows: 260 };
      if (url.endsWith("/download")) return { download_url: "http://files.example/1" };
      return { reports: [] };
    });
    showViewer();
    await userEvent.click(await screen.findByRole("button", { name: "Export CSV" }));
    expect(await screen.findByText("The file has 200 of 260 records.")).toBeInTheDocument();
  });

  it("renders declared parameters and runs on submit", async () => {
    const user = userEvent.setup();
    const posts: string[] = [];
    stubFetch((url) => {
      if (url.includes("/reports/query")) {
        return {
          reports: [
            {
              key: "t99.widgets",
              title: "Widgets by status",
              parameters: [{ name: "status", type: "text", required: false, default: null }],
            },
          ],
        };
      }
      if (url.includes("/run/query/")) {
        posts.push(url);
        return PAYLOAD;
      }
      return { items: [] };
    });
    showViewer();
    expect(await screen.findByLabelText("status")).toBeInTheDocument();
    await user.click(await screen.findByRole("button", { name: "Run" }));
    await waitFor(() => expect(posts.length).toBeGreaterThan(0));
    expect(await screen.findByText("Acme")).toBeInTheDocument();
  });
});

describe("a report as a file", () => {
  it.each([true, false])("is offered when the server allows it (%s)", async (allowed) => {
    stubFetch((url) =>
      url.includes("/run/query/") ? { ...PAYLOAD, can_export: allowed } : { reports: [] },
    );
    showViewer();
    expect(await screen.findByText("Acme")).toBeInTheDocument();
    expect(screen.queryAllByRole("button", { name: /export/i })).toHaveLength(allowed ? 2 : 0);
  });
});

describe("DashboardsPage", () => {
  it("creates a dashboard through the generic API", async () => {
    const user = userEvent.setup();
    const posts: string[] = [];
    stubFetch((url, init) => {
      if (url.endsWith("/reporting.Dashboard") && init?.method === "POST") {
        posts.push(url);
        return { id: "d1", title: "Ops", version: 1, layout: { widgets: [] } };
      }
      return { items: [] };
    });
    renderAt("/reporting/dashboards", <DashboardsPage />);
    await user.type(await screen.findByPlaceholderText("New dashboard"), "Ops");
    await user.click(await screen.findByRole("button", { name: "New dashboard" }));
    await waitFor(() => expect(posts.length).toBeGreaterThan(0));
  });
});

describe("DashboardPage", () => {
  const W1 = { id: "w1", title: "W", kind: "number", params: {} };
  const W2 = { id: "w2", title: "X", kind: "number", params: {} };
  const W3 = { id: "w3", title: "Theirs", kind: "number", params: {} };

  interface Sent {
    layout: { widgets: { id: string; title: string }[] };
    version: number;
  }

  /** Opens the page on a small server; `stored` is the layout as the API answers it: as text. */
  function openDashboard(stored: unknown, conflicts = 0): Sent[] {
    const patches: Sent[] = [];
    let layout = stored;
    let version = 1;
    let refuse = conflicts;
    stubFetch((url, init) => {
      if (url.includes("/dashboards/d1/run")) {
        const { widgets } = JSON.parse(layout as string) as Sent["layout"];
        return {
          dashboard_id: "d1",
          widgets: widgets.map((widget) => ({ ...widget, result: PAYLOAD, error: null })),
        };
      }
      if (url.includes("/reporting.Dashboard/d1")) {
        if (init?.method === "PATCH") {
          const sent = JSON.parse(init.body as string) as Sent;
          patches.push(sent);
          if (refuse > 0) {
            refuse -= 1;
            version += 1;
            layout = JSON.stringify({ widgets: [W1, W2, W3] });
            return 409;
          }
          version += 1;
          layout = JSON.stringify(sent.layout);
        }
        return { id: "d1", title: "Ops", version, layout };
      }
      return 404;
    });
    render(
      <I18nProvider initialLanguage="en">
        <MemoryRouter initialEntries={["/reporting/dashboards/d1"]}>
          <Link to="/reporting/dashboards/gone">Other</Link>
          <Routes>
            <Route path="/reporting/dashboards/:id" element={<DashboardPage />} />
          </Routes>
        </MemoryRouter>
      </I18nProvider>,
    );
    return patches;
  }

  /** Titles of the shown widgets, top to bottom. */
  function shown(): (string | null)[] {
    return screen.queryAllByRole("toolbar").map((bar) => bar.getAttribute("aria-label"));
  }

  async function addWidget(user: ReturnType<typeof userEvent.setup>, title: string) {
    await user.type(await screen.findByLabelText("Widget title"), title);
    await user.type(await screen.findByLabelText("Report id or query key"), "r1");
    await user.click(await screen.findByRole("button", { name: "Add widget" }));
  }

  it("keeps the stored widgets when one is added, also the second time", async () => {
    const user = userEvent.setup();
    const patches = openDashboard(JSON.stringify({ widgets: [W1, W2] }));
    await waitFor(() => expect(shown()).toEqual(["W", "X"]));

    await addWidget(user, "New");
    await waitFor(() => expect(patches).toHaveLength(1));
    expect(patches[0]?.layout.widgets).toMatchObject([W1, W2, { title: "New" }]);
    await waitFor(() => expect(shown()).toEqual(["W", "X", "New"]));

    await addWidget(user, "Newer");
    await waitFor(() => expect(patches).toHaveLength(2));
    expect(patches[1]?.layout.widgets).toMatchObject([
      W1,
      W2,
      { title: "New" },
      { title: "Newer" },
    ]);
  });

  /** A dashboard behind the API's rules for keys and versions; `cuts` says which answers get lost. */
  function openStored(...cuts: ("lost" | "cut" | "fine")[]) {
    const row = { id: "d1", title: "Ops", version: 1, layout: JSON.stringify({ widgets: [W1] }) };
    const answers = new Map<string | null, { sent: unknown; answer: string }>();
    const kept = { answers: true };
    stubFetch((url, init) => {
      if (url.includes("/run")) return { dashboard_id: "d1", widgets: [] };
      if (init?.method !== "PATCH") return { ...row };
      const key = new Headers(init.headers).get("Idempotency-Key");
      const before = answers.get(key);
      if (before !== undefined && !kept.answers) {
        const details = { records: [{ entity: "reporting.Dashboard", id: "d1" }] };
        return Response.json({ title: "Already done", details }, { status: 410 });
      }
      if (before !== undefined && before.sent !== init.body) {
        const errors = [{ field: "Idempotency-Key", message: "used" }];
        return Response.json({ title: "used", errors }, { status: 422 });
      }
      if (before === undefined) {
        const sent = JSON.parse(init.body as string) as { version: number; layout: unknown };
        if (sent.version !== row.version) return 409;
        Object.assign(row, { version: row.version + 1, layout: JSON.stringify(sent.layout) });
        answers.set(key, { sent: init.body, answer: JSON.stringify(row) });
      }
      const answer = answers.get(key)?.answer ?? "";
      const cut = cuts.shift() ?? "fine";
      if (cut === "lost") return new TypeError("Failed to fetch");
      return new Response(cut === "cut" ? answer.slice(0, 20) : answer);
    });
    renderAt(
      "/reporting/dashboards/d1",
      <Routes>
        <Route path="/reporting/dashboards/:id" element={<DashboardPage />} />
      </Routes>,
    );
    const stored = () => JSON.parse(row.layout) as { widgets: { title: string }[] };
    return { row, kept, titles: () => stored().widgets.map((widget) => widget.title) };
  }

  it.each(["lost", "cut"] as const)(
    "adds a widget once when the answer is %s, and keeps it typed until then",
    async (how) => {
      const user = userEvent.setup();
      const { titles } = openStored(how);
      const scrolled = vi.spyOn(Element.prototype, "scrollIntoView");
      await screen.findByText("Ops");
      await addWidget(user, "New");
      const alert = await screen.findByRole("alert");
      expect(alert).toHaveTextContent(/not known whether this went/);
      expect(scrolled.mock.contexts).toEqual([alert]);
      expect(screen.getByLabelText("Widget title")).toHaveValue("New");
      expect(screen.getByLabelText("Report id or query key")).toHaveValue("r1");
      await user.click(screen.getByRole("button", { name: "Add widget" }));
      await waitFor(() => expect(screen.getByLabelText("Widget title")).toHaveValue(""));
      expect(titles()).toEqual(["W", "New"]);
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    },
  );

  it("adds a widget once when the lost answer is no longer kept", async () => {
    const user = userEvent.setup();
    const { kept, titles } = openStored("lost");
    await screen.findByText("Ops");
    await addWidget(user, "New");
    await screen.findByRole("alert");
    kept.answers = false;
    await user.click(screen.getByRole("button", { name: "Add widget" }));
    await waitFor(() => expect(screen.getByLabelText("Widget title")).toHaveValue(""));
    expect(titles()).toEqual(["W", "New"]);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("takes a widget that was changed after a lost answer in place of the first", async () => {
    const user = userEvent.setup();
    const { titles } = openStored("lost");
    await screen.findByText("Ops");
    await addWidget(user, "New");
    await screen.findByRole("alert");
    await user.type(screen.getByLabelText("Widget title"), "er");
    await user.click(screen.getByRole("button", { name: "Add widget" }));
    await waitFor(() => expect(screen.getByLabelText("Widget title")).toHaveValue(""));
    expect(titles()).toEqual(["W", "Newer"]);
  });

  it("loads the layout again when a colleague changed it, and keeps what is typed", async () => {
    const user = userEvent.setup();
    const { row, titles } = openStored();
    await screen.findByText("Ops");
    Object.assign(row, { version: 2, layout: JSON.stringify({ widgets: [W1, W2] }) });
    await addWidget(user, "New");
    expect(await screen.findByRole("alert")).toHaveTextContent(/changed elsewhere/);
    expect(screen.getByLabelText("Widget title")).toHaveValue("New");
    await user.click(screen.getByRole("button", { name: "Add widget" }));
    await waitFor(() => expect(titles()).toEqual(["W", "X", "New"]));
  });

  it("does not add a widget again that a colleague's layout has already", async () => {
    const user = userEvent.setup();
    const { row, titles } = openStored("lost");
    await screen.findByText("Ops");
    await addWidget(user, "New");
    expect(await screen.findByRole("alert")).toHaveTextContent(/not known whether this went/);
    // It went through, and a colleague has changed something else since.
    const { widgets } = JSON.parse(row.layout) as { widgets: unknown[] };
    Object.assign(row, { version: 3, layout: JSON.stringify({ widgets: [...widgets, W2] }) });
    await user.type(screen.getByLabelText("Widget title"), "er");
    await user.click(screen.getByRole("button", { name: "Add widget" }));
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent(/changed elsewhere/));
    await user.click(screen.getByRole("button", { name: "Add widget" }));
    await waitFor(() => expect(screen.getByLabelText("Widget title")).toHaveValue(""));
    expect(titles()).toEqual(["W", "X", "Newer"]);
  });

  /** Two dashboards whose answers to saves and runs wait until the test lets them go. */
  function openHeld() {
    const layouts: Record<string, string> = {
      d1: JSON.stringify({ widgets: [W1, W2] }),
      d2: JSON.stringify({ widgets: [W3] }),
    };
    const saves: (() => void)[] = [];
    const runs: (() => void)[] = [];
    let holding = false;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = input instanceof Request ? input.url : String(input);
        const id = /\/(d\d)(\/|$)/.exec(url)?.[1];
        if (id === undefined) return new Response(null, { status: 404 });
        const isSave = init?.method === "PATCH";
        if (isSave) {
          const { layout } = JSON.parse(init.body as string) as { layout: unknown };
          layouts[id] = JSON.stringify(layout);
        }
        const layout = layouts[id] ?? "";
        const { widgets } = JSON.parse(layout) as { widgets: object[] };
        const isRun = url.endsWith("/run");
        if (holding && (isSave || isRun)) {
          await new Promise<void>((resolve) => (isSave ? saves : runs).push(resolve));
        }
        if (!isRun) return Response.json({ id, title: `Board ${id}`, version: 1, layout });
        const results = widgets.map((widget) => ({ ...widget, result: null, error: null }));
        return Response.json({ dashboard_id: id, widgets: results });
      }),
    );
    renderAt(
      "/reporting/dashboards/d1",
      <>
        <Link to="/reporting/dashboards/d2">Other</Link>
        <Routes>
          <Route path="/reporting/dashboards/:id" element={<DashboardPage />} />
        </Routes>
      </>,
    );
    return { saves, runs, hold: () => (holding = true) };
  }

  it("takes no second change while one is being saved, and keeps the focus", async () => {
    const user = userEvent.setup();
    const { saves, runs, hold } = openHeld();
    await waitFor(() => expect(shown()).toEqual(["W", "X"]));
    hold();
    const [first] = await screen.findAllByRole("button", { name: "Remove" });
    await user.click(first!);
    expect(first).toHaveFocus();
    expect(first).toHaveAttribute("aria-disabled", "true");
    await user.click(screen.getAllByRole("button", { name: "Move up" })[1]!);
    expect(saves).toHaveLength(1);
    saves[0]?.();
    await waitFor(() => expect(first).toHaveAttribute("aria-disabled", "false"));
    await waitFor(() => expect(runs).toHaveLength(1));
    runs[0]?.();
    await waitFor(() => expect(shown()).toEqual(["X"]));
  });

  it("shows the latest change, also when an older run answers last", async () => {
    const user = userEvent.setup();
    const { saves, runs, hold } = openHeld();
    await waitFor(() => expect(shown()).toEqual(["W", "X"]));
    hold();
    const [down] = await screen.findAllByRole("button", { name: "Move down" });
    await user.click(down!);
    saves[0]?.();
    await waitFor(() => expect(runs).toHaveLength(1));
    await user.click(screen.getAllByRole("button", { name: "Remove" })[0]!);
    saves[1]?.();
    await waitFor(() => expect(runs).toHaveLength(2));
    runs[1]?.();
    await waitFor(() => expect(shown()).toEqual(["X"]));
    runs[0]?.();
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(shown()).toEqual(["X"]);
  });

  it("stays with the dashboard opened since, when a save is answered late", async () => {
    const user = userEvent.setup();
    const { saves, runs, hold } = openHeld();
    await waitFor(() => expect(shown()).toEqual(["W", "X"]));
    hold();
    const [first] = await screen.findAllByRole("button", { name: "Remove" });
    await user.click(first!);
    await user.click(screen.getByRole("link", { name: "Other" }));
    expect(await screen.findByText("Board d2")).toBeInTheDocument();
    expect(shown()).toEqual([]);
    saves[0]?.();
    await waitFor(() => expect(runs).toHaveLength(2));
    for (const answer of runs.reverse()) answer();
    await waitFor(() => expect(shown()).toEqual(["Theirs"]));
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(shown()).toEqual(["Theirs"]);
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Board d2");
  });

  it("moves and removes one widget and keeps the other", async () => {
    const user = userEvent.setup();
    const patches = openDashboard(JSON.stringify({ widgets: [W1, W2] }));
    const down = await screen.findAllByRole("button", { name: "Move down" });
    await user.click(down[0]!);
    await waitFor(() => expect(patches).toHaveLength(1));
    expect(patches[0]?.layout.widgets.map((widget) => widget.id)).toEqual(["w2", "w1"]);
    await waitFor(() => expect(shown()).toEqual(["X", "W"]));

    await user.click(screen.getAllByRole("button", { name: "Remove" })[1]!);
    await waitFor(() => expect(patches).toHaveLength(2));
    expect(patches[1]?.layout.widgets.map((widget) => widget.id)).toEqual(["w2"]);
    await waitFor(() => expect(shown()).toEqual(["X"]));
  });

  it("shows somebody else's widgets after a conflict, and keeps them", async () => {
    const user = userEvent.setup();
    const patches = openDashboard(JSON.stringify({ widgets: [W1, W2] }), 1);
    await waitFor(() => expect(shown()).toEqual(["W", "X"]));
    await addWidget(user, "New");
    await waitFor(() => expect(shown()).toEqual(["W", "X", "Theirs"]));

    await user.click(screen.getByRole("button", { name: "Add widget" }));
    await waitFor(() => expect(shown()).toEqual(["W", "X", "Theirs", "New"]));
    expect(patches[1]?.version).toBe(2);
  });

  it("keeps what else the layout holds", async () => {
    const user = userEvent.setup();
    const patches = openDashboard(JSON.stringify({ columns: 3, widgets: [W1] }));
    await waitFor(() => expect(shown()).toEqual(["W"]));
    await addWidget(user, "New");
    await waitFor(() => expect(patches).toHaveLength(1));
    expect(patches[0]?.layout).toMatchObject({ columns: 3, widgets: [W1, { title: "New" }] });
  });

  it("never saves into the dashboard that was open before", async () => {
    const user = userEvent.setup();
    const patches = openDashboard(JSON.stringify({ widgets: [W1] }));
    await waitFor(() => expect(shown()).toEqual(["W"]));
    await user.click(screen.getByRole("link", { name: "Other" }));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(shown()).toEqual([]);
    await addWidget(user, "New");
    expect(patches).toEqual([]);
  });

  it.each(["{broken", '"text"', "null", '{"widgets": 3}'])(
    "never saves over a layout it can't read: %s",
    async (stored) => {
      const user = userEvent.setup();
      const patches = openDashboard(stored);
      expect(await screen.findByRole("alert")).toBeInTheDocument();
      await addWidget(user, "New");
      expect(patches).toEqual([]);
    },
  );
});
