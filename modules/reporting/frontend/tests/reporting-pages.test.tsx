/**
 * Reporting page tests (issue #53): list, builder, viewer and
 * dashboards render against a stubbed backend. Async catalog loading
 * uses findBy; the module index is imported for its catalog side
 * effect, like the real shell.
 */
import { I18nProvider } from "@justerp/engine";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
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

describe("ReportViewerPage", () => {
  it("says that a file is gone instead of waiting for it", async () => {
    stubFetch((url) => {
      if (url.includes("/run/query/")) return { ...PAYLOAD, can_export: true };
      if (url.endsWith("/runs")) return { run_id: "run-1", status: "pending" };
      if (url.endsWith("/runs/run-1")) return { run_id: "run-1", status: "expired" };
      return { reports: [] };
    });
    render(
      <I18nProvider initialLanguage="en">
        <MemoryRouter initialEntries={["/reporting/query/t99.widgets"]}>
          <Routes>
            <Route path="/reporting/query/:key" element={<ReportViewerPage />} />
          </Routes>
        </MemoryRouter>
      </I18nProvider>,
    );
    await userEvent.click(await screen.findByRole("button", { name: "Export CSV" }));
    expect(
      await screen.findByText(
        "This file is no longer available. Export again.",
        {},
        { timeout: 3000 },
      ),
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
    render(
      <I18nProvider initialLanguage="en">
        <MemoryRouter initialEntries={["/reporting/query/t99.widgets"]}>
          <Routes>
            <Route path="/reporting/query/:key" element={<ReportViewerPage />} />
          </Routes>
        </MemoryRouter>
      </I18nProvider>,
    );
    await userEvent.click(await screen.findByRole("button", { name: "Export CSV" }));
    expect(
      await screen.findByText("The file has 200 of 260 records.", {}, { timeout: 3000 }),
    ).toBeInTheDocument();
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
    render(
      <I18nProvider initialLanguage="en">
        <MemoryRouter initialEntries={["/reporting/query/t99.widgets"]}>
          <Routes>
            <Route path="/reporting/query/:key" element={<ReportViewerPage />} />
          </Routes>
        </MemoryRouter>
      </I18nProvider>,
    );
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
    render(
      <I18nProvider initialLanguage="en">
        <MemoryRouter initialEntries={["/reporting/query/t99.widgets"]}>
          <Routes>
            <Route path="/reporting/query/:key" element={<ReportViewerPage />} />
          </Routes>
        </MemoryRouter>
      </I18nProvider>,
    );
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

  /** Opens the page; `stored` is the layout as the API answers it: as text. */
  function openDashboard(stored: unknown): { layout: { widgets: { id: string }[] } }[] {
    const patches: { layout: { widgets: { id: string }[] } }[] = [];
    stubFetch((url, init) => {
      if (url.includes("/dashboards/d1/run")) {
        return {
          dashboard_id: "d1",
          widgets: [W1, W2].map((widget) => ({ ...widget, result: PAYLOAD, error: null })),
        };
      }
      if (url.includes("/reporting.Dashboard/d1")) {
        if (init?.method === "PATCH") {
          const sent = JSON.parse(init.body as string) as (typeof patches)[number];
          patches.push(sent);
          return { id: "d1", title: "Ops", version: 2, layout: JSON.stringify(sent.layout) };
        }
        return { id: "d1", title: "Ops", version: 1, layout: stored };
      }
      return { items: [] };
    });
    render(
      <I18nProvider initialLanguage="en">
        <MemoryRouter initialEntries={["/reporting/dashboards/d1"]}>
          <Routes>
            <Route path="/reporting/dashboards/:id" element={<DashboardPage />} />
          </Routes>
        </MemoryRouter>
      </I18nProvider>,
    );
    return patches;
  }

  async function addWidget(user: ReturnType<typeof userEvent.setup>, title: string) {
    await user.type(await screen.findByLabelText("Widget title"), title);
    await user.type(await screen.findByLabelText("Report id or query key"), "r1");
    await user.click(await screen.findByRole("button", { name: "Add widget" }));
  }

  it("keeps the stored widgets when one is added, also the second time", async () => {
    const user = userEvent.setup();
    const patches = openDashboard(JSON.stringify({ widgets: [W1, W2] }));
    expect(await screen.findAllByText("Acme")).not.toHaveLength(0);

    await addWidget(user, "New");
    await waitFor(() => expect(patches).toHaveLength(1));
    expect(patches[0]?.layout.widgets).toMatchObject([W1, W2, { title: "New" }]);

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
    stubFetch((url, init) => {
      if (url.includes("/run")) return { dashboard_id: "d1", widgets: [] };
      if (init?.method !== "PATCH") return { ...row };
      const key = new Headers(init.headers).get("Idempotency-Key");
      const before = answers.get(key);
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
    return { row, titles: () => stored().widgets.map((widget) => widget.title) };
  }

  it.each(["lost", "cut"] as const)(
    "adds a widget once when the answer is %s, and keeps it typed until then",
    async (how) => {
      const user = userEvent.setup();
      const { titles } = openStored(how);
      await screen.findByText("Ops");
      await addWidget(user, "New");
      expect(await screen.findByRole("alert")).toHaveTextContent(/not known whether this went/);
      expect(screen.getByLabelText("Widget title")).toHaveValue("New");
      expect(screen.getByLabelText("Report id or query key")).toHaveValue("r1");
      await user.click(screen.getByRole("button", { name: "Add widget" }));
      await waitFor(() => expect(screen.getByLabelText("Widget title")).toHaveValue(""));
      expect(titles()).toEqual(["W", "New"]);
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    },
  );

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

  it("moves and removes one widget and keeps the other", async () => {
    const user = userEvent.setup();
    const patches = openDashboard(JSON.stringify({ widgets: [W1, W2] }));
    const down = await screen.findAllByRole("button", { name: "Move down" });
    await user.click(down[0]!);
    await waitFor(() => expect(patches).toHaveLength(1));
    expect(patches[0]?.layout.widgets.map((widget) => widget.id)).toEqual(["w2", "w1"]);

    await user.click(screen.getAllByRole("button", { name: "Remove" })[0]!);
    await waitFor(() => expect(patches).toHaveLength(2));
    expect(patches[1]?.layout.widgets.map((widget) => widget.id)).toEqual(["w2"]);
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
