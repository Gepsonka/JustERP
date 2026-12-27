/**
 * Home page suite (issue #178): apps tiles from navigation, live chart
 * cards from the aggregate endpoint, and the calm empty state.
 */
import { frontendRegistry } from "@justerp/engine";
import "@testing-library/jest-dom/vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, describe, expect, it, vi } from "vitest";
import { customerListView, customerMeta, customerRecords } from "../test/fixtures.js";
import { fakeBackend } from "../test/msw/handlers.js";
import { server } from "../test/msw/server.js";
import { renderWithProviders } from "../test/render.js";
import { entityCandidates, groupableField, HomePage } from "./HomePage.js";

class SizedResizeObserver {
  private callback: ResizeObserverCallback;
  constructor(callback: ResizeObserverCallback) {
    this.callback = callback;
  }
  observe(): void {
    this.callback([{ contentRect: { width: 600, height: 400 } } as ResizeObserverEntry], this);
  }
  unobserve(): void {}
  disconnect(): void {}
}

globalThis.ResizeObserver = SizedResizeObserver;

const ENTITY = "crm.Customer";

function useBackend(groups: { key: string; label: string; value: number }[]): void {
  // The aggregate route must win over fakeBackend's `/:id` detail route:
  // MSW matches handlers in registration order.
  server.use(
    http.get(`/api/v1/resource/${ENTITY}/aggregate`, () =>
      HttpResponse.json({ groups, total: groups.reduce((sum, item) => sum + item.value, 0) }),
    ),
    ...fakeBackend(ENTITY, {
      meta: customerMeta,
      listView: customerListView,
      records: customerRecords,
    }),
  );
}

describe("home helpers", () => {
  it("keeps entity list paths and drops the rest", () => {
    expect(entityCandidates(["/app/crm.Customer", "/login", "/app/crm.Order/lines"])).toEqual([
      "crm.Customer",
    ]);
  });

  it("picks the first select field for grouping", () => {
    expect(groupableField(customerMeta.fields)).toEqual({ name: "status", label: "Status" });
    expect(groupableField([{ name: "title", type: "data" }])).toBeNull();
  });
});

describe("HomePage", () => {
  it("renders apps tiles and a donut chart from the aggregate endpoint", async () => {
    useBackend([
      { key: "Active", label: "Active", value: 2 },
      { key: "Lead", label: "Lead", value: 1 },
    ]);
    const user = userEvent.setup();
    renderWithProviders(<HomePage />);

    expect(screen.getByRole("heading", { name: "Home" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Your apps" })).toBeInTheDocument();
    const apps = await screen.findByRole("link", { name: /crm\.Customer/ });
    expect(apps).toHaveAttribute("href", "/app/crm.Customer");

    await waitFor(() => {
      expect(screen.getByRole("img", { name: "Customer by Status" })).toBeInTheDocument();
    });
    // Recharts paints legend labels a tick after the SVG lands (as in the ui suite).
    await waitFor(() => {
      expect(screen.getAllByText("Active").length).toBeGreaterThan(0);
    });

    // The chart card carries the accessible summary plus a data table.
    await user.click(screen.getByRole("button", { name: "Show data" }));
    const table = screen.getByRole("table");
    expect(within(table).getByText("Active")).toBeInTheDocument();
    expect(within(table).getByText("Lead")).toBeInTheDocument();
  });

  it("renders bars when there are more than six groups", async () => {
    useBackend(
      Array.from({ length: 7 }, (_, index) => ({
        key: `s${index}`,
        label: `State ${index}`,
        value: index + 1,
      })),
    );
    const { container } = renderWithProviders(<HomePage />);
    await waitFor(() => {
      expect(screen.getByRole("img", { name: "Customer by Status" })).toBeInTheDocument();
    });
    await waitFor(() => {
      expect(container.querySelectorAll(".recharts-bar-rectangle").length).toBeGreaterThan(0);
    });
  });

  it("shows a calm empty state when nothing is chartable", async () => {
    useBackend([]);
    renderWithProviders(<HomePage />);
    await waitFor(() => {
      expect(
        screen.getByText("Charts will appear here when there is data to summarize."),
      ).toBeInTheDocument();
    });
    expect(screen.queryByRole("img")).not.toBeInTheDocument();
  });

  it("stays calm when the aggregate endpoint errors", async () => {
    server.use(
      http.get(`/api/v1/resource/${ENTITY}/aggregate`, () =>
        HttpResponse.json({ title: "forbidden" }, { status: 403 }),
      ),
      ...fakeBackend(ENTITY, {
        meta: customerMeta,
        listView: customerListView,
        records: customerRecords,
      }),
    );
    renderWithProviders(<HomePage />);
    await waitFor(() => {
      expect(
        screen.getByText("Charts will appear here when there is data to summarize."),
      ).toBeInTheDocument();
    });
  });
});

describe("HomePage cards of modules (issue #490)", () => {
  afterEach(() => {
    frontendRegistry.unregisterModule("sundial");
  });

  it("shows them on the start page", async () => {
    useBackend([]);
    frontendRegistry.registerModule({
      name: "sundial",
      slots: { "app.dashboard.widgets": () => <p>Half past ten</p> },
    });
    renderWithProviders(<HomePage />);
    expect(await screen.findByText("Half past ten")).toBeInTheDocument();
  });

  it("keeps the start page when one of them breaks", async () => {
    useBackend([]);
    const silenced = vi.spyOn(console, "error").mockImplementation(() => undefined);
    frontendRegistry.registerModule({
      name: "sundial",
      slots: {
        "app.dashboard.widgets": () => {
          throw new Error("no sun");
        },
      },
    });
    renderWithProviders(<HomePage />);
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Your apps" })).toBeInTheDocument();
    silenced.mockRestore();
  });
});
