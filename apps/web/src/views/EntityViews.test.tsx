import { useFeatureStore } from "@justerp/engine";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  approvalKanbanView,
  approvalMeta,
  approvalRecords,
  customerKanbanView,
  customerListView,
  customerMeta,
  customerRecords,
  taskCalendarView,
  taskMeta,
  taskRecords,
} from "../test/fixtures.js";
import { fakeBackend } from "../test/msw/handlers.js";
import { server } from "../test/msw/server.js";
import { renderWithProviders } from "../test/render.js";
import { dayKeyOfDate } from "./calendar.js";
import { CalendarView } from "./CalendarView.js";
import { EntityViews } from "./EntityViews.js";

const TASK = "test.Task";
const CUSTOMER = "test.Customer";

/** Records dated relative to today, clamped to the visible month. */
function datedTaskRecords(): Record<string, unknown>[] {
  const now = new Date();
  const monthEnd = new Date(now.getFullYear(), now.getMonth() + 1, 0).getDate();
  const at = (offset: number): string =>
    dayKeyOfDate(
      new Date(now.getFullYear(), now.getMonth(), Math.min(now.getDate() + offset, monthEnd)),
    );
  return [
    { ...taskRecords[0], due_date: at(0) },
    { ...taskRecords[1], due_date: at(2) },
  ];
}

function useTaskBackend() {
  server.use(
    ...fakeBackend(TASK, {
      meta: taskMeta,
      calendarView: taskCalendarView,
      records: datedTaskRecords(),
    }),
  );
}

describe("<CalendarView>", () => {
  afterEach(() => vi.unstubAllEnvs());

  it("renders month cells with the events of the current month", async () => {
    useTaskBackend();
    renderWithProviders(<CalendarView entity={TASK} />, {
      route: `/app/${TASK}?view=calendar`,
    });

    // The agenda fallback and the grid both render in JSDOM (no media
    // queries), so scope event assertions to the grid.
    const grid = await screen.findByRole("grid", { name: "Month view" });
    expect(within(grid).getByText("Write report")).toBeInTheDocument();
    expect(within(grid).getByText("Review draft")).toBeInTheDocument();
  });

  it("switches to week mode and back", async () => {
    useTaskBackend();
    const user = userEvent.setup();
    renderWithProviders(<CalendarView entity={TASK} />);

    await screen.findByRole("grid", { name: "Month view" });
    await user.click(screen.getByRole("button", { name: "Week" }));
    expect(screen.getByRole("list", { name: "Week view" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Month" }));
    expect(screen.getByRole("grid", { name: "Month view" })).toBeInTheDocument();
  });

  it("links events to the record form", async () => {
    useTaskBackend();
    renderWithProviders(<CalendarView entity={TASK} />);

    const grid = await screen.findByRole("grid", { name: "Month view" });
    const link = within(grid).getByRole("link", { name: "Write report" });
    expect(link.getAttribute("href")).toBe(`/app/${TASK}/task-1`);
  });

  it("asks for the days of the person, not of UTC, when the events have a time", async () => {
    vi.stubEnv("TZ", "Europe/Budapest");
    const asked: string[] = [];
    const fields = taskMeta.fields.map((field) =>
      field.type === "date" ? { ...field, type: "datetime" } : field,
    );
    server.use(
      http.get(`/api/v1/resource/${TASK}`, ({ request }) => {
        asked.push(new URL(request.url).searchParams.get("filters") ?? "");
        return HttpResponse.json({ items: [], next_cursor: null });
      }),
      ...fakeBackend(TASK, {
        meta: { ...taskMeta, fields },
        calendarView: taskCalendarView,
        records: [],
      }),
    );
    renderWithProviders(<CalendarView entity={TASK} />);
    await waitFor(() => expect(asked.at(-1)).toMatch(/T2[23]:00:00\+00:00.*T2[23]:00:00\+00:00/));
  });
});

describe("<EntityViews>", () => {
  // Renderer-gated switcher buttons (§9.12) read the feature store:
  // seed it on (a configured deployment), so these tests cover view
  // logic instead of gating (gating itself is covered in
  // engine/features.test.tsx). The MSW backend has no `/features`
  // handler, which would otherwise leave the store unknown forever.
  beforeEach(() => {
    useFeatureStore.getState().setAvailableIds(["views.kanban", "views.calendar"]);
  });

  it("offers only the views the entity really has", async () => {
    server.use(
      ...fakeBackend(CUSTOMER, {
        meta: customerMeta,
        listView: customerListView,
        kanbanView: customerKanbanView,
        records: customerRecords,
      }),
    );
    renderWithProviders(<EntityViews entity={CUSTOMER} />);

    const group = await screen.findByRole("group", { name: "Views" });
    expect(group).toHaveTextContent("List");
    expect(group).toHaveTextContent("Kanban");
    expect(group).not.toHaveTextContent("Calendar");
  });

  it("remembers the last view per entity", async () => {
    server.use(
      ...fakeBackend(CUSTOMER, {
        meta: customerMeta,
        listView: customerListView,
        kanbanView: customerKanbanView,
        records: customerRecords,
      }),
    );
    const user = userEvent.setup();
    window.localStorage.clear();
    const { unmount } = renderWithProviders(<EntityViews entity={CUSTOMER} />);
    await user.click(await screen.findByRole("button", { name: "Kanban" }));
    unmount();

    renderWithProviders(<EntityViews entity={CUSTOMER} />);
    expect(
      await screen.findByRole("button", { name: "Kanban", pressed: true as never }),
    ).toBeInTheDocument();
  });

  it("honours a deep-linked ?view= parameter", async () => {
    server.use(
      ...fakeBackend(CUSTOMER, {
        meta: customerMeta,
        listView: customerListView,
        kanbanView: customerKanbanView,
        records: customerRecords,
      }),
    );
    window.localStorage.clear();
    renderWithProviders(<EntityViews entity={CUSTOMER} />, {
      route: `/app/${CUSTOMER}?view=kanban`,
    });

    expect(await screen.findByRole("heading", { name: "Lead" })).toBeInTheDocument();
  });

  it("offers a board by workflow state, which no field lists", async () => {
    server.use(
      ...fakeBackend(CUSTOMER, {
        meta: approvalMeta,
        listView: customerListView,
        kanbanView: approvalKanbanView,
        records: approvalRecords,
      }),
    );
    window.localStorage.clear();
    const { unmount } = renderWithProviders(<EntityViews entity={CUSTOMER} />);
    await userEvent.click(await screen.findByRole("button", { name: "Kanban" }));
    const approved = await screen.findByRole("region", { name: /Approved/ });
    expect(await within(approved).findByText("Acme")).toBeInTheDocument();
    unmount();

    window.localStorage.clear();
    renderWithProviders(<EntityViews entity={CUSTOMER} />, {
      route: `/app/${CUSTOMER}?view=kanban`,
    });
    expect(await screen.findByRole("region", { name: /Approved/ })).toBeInTheDocument();
  });

  it("offers no board by workflow state without a workflow", async () => {
    server.use(
      ...fakeBackend(CUSTOMER, {
        meta: customerMeta,
        listView: customerListView,
        kanbanView: approvalKanbanView,
        records: customerRecords,
      }),
    );
    window.localStorage.clear();
    renderWithProviders(<EntityViews entity={CUSTOMER} />, {
      route: `/app/${CUSTOMER}?view=kanban`,
    });
    expect(await screen.findByText("Acme")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Kanban" })).not.toBeInTheDocument();
  });
});
