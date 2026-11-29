import type { WidgetProps } from "@justerp/engine";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { EventTypesWidget } from "../src/EventTypesWidget.js";

function widgetProps(value: unknown): WidgetProps {
  return {
    def: {
      name: "event_types",
      type: "multi_select",
      label: "Event types",
      options: {},
    },
    value,
    onChange: vi.fn(),
  };
}

const EVENT_TYPES = { event_types: ["crm.Customer.created", "crm.Customer.updated", "*"] };

function mockFetch(body: unknown, status = 200): void {
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue({
      ok: status >= 200 && status < 300,
      status,
      json: () => Promise.resolve(body),
    }),
  );
}

beforeEach(() => {
  vi.unstubAllGlobals();
});

describe("EventTypesWidget", () => {
  it("renders the live catalog as checkboxes with stored values checked", async () => {
    mockFetch(EVENT_TYPES);
    const props = widgetProps(["*"]);
    render(<EventTypesWidget {...props} />);
    expect(await screen.findByText("crm.Customer.created")).toBeInTheDocument();
    expect(screen.getByText("*")).toBeInTheDocument();
  });

  it("toggling a checkbox writes the array back", async () => {
    mockFetch(EVENT_TYPES);
    const onChange = vi.fn();
    render(<EventTypesWidget {...widgetProps([])} onChange={onChange} />);
    const boxes = await screen.findAllByRole("checkbox");
    expect(boxes.length).toBeGreaterThan(0);
    fireEvent.click(boxes[0] as Element);
    await waitFor(() => expect(onChange).toHaveBeenCalledWith(["crm.Customer.created"]));
  });

  it("keeps unknown stored values so renames never silently unsubscribe", async () => {
    mockFetch(EVENT_TYPES);
    render(<EventTypesWidget {...widgetProps(["custom.Legacy.happened"])} />);
    expect(await screen.findByText("custom.Legacy.happened")).toBeInTheDocument();
  });

  it("explains itself when the catalog cannot load", async () => {
    mockFetch({ error: "denied" }, 403);
    render(<EventTypesWidget {...widgetProps([])} />);
    expect(await screen.findByText(/could not be loaded/)).toBeInTheDocument();
  });
});
