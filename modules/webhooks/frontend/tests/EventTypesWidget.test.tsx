import { I18nProvider, type WidgetProps } from "@justerp/engine";
import { fireEvent, render as renderBare, screen, waitFor } from "@testing-library/react";
import type { ReactElement } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { EventTypesWidget } from "../src/EventTypesWidget.js";
import "../src/index.js";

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

function render(widget: ReactElement): ReturnType<typeof renderBare> {
  return renderBare(widget, {
    wrapper: ({ children }) => <I18nProvider initialLanguage="en">{children}</I18nProvider>,
  });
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

  it.each([
    ["en", "missing", /JUSTERP_WEBHOOK_SECRET_KEY is not set/],
    ["en", "invalid", /JUSTERP_WEBHOOK_SECRET_KEY is not a valid key/],
    ["hu", "missing", /JUSTERP_WEBHOOK_SECRET_KEY nincs beállítva/],
  ])("says in %s that the server's key is %s", async (language, serverKey, text) => {
    mockFetch({ ...EVENT_TYPES, server_key: serverKey });
    renderBare(
      <I18nProvider initialLanguage={language}>
        <EventTypesWidget {...widgetProps([])} />
      </I18nProvider>,
    );
    expect(await screen.findByText(text)).toBeInTheDocument();
  });

  it("says nothing about a key that works", async () => {
    mockFetch({ ...EVENT_TYPES, server_key: "set" });
    render(<EventTypesWidget {...widgetProps([])} />);
    await screen.findByText("crm.Customer.created");
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("explains in Hungarian that the catalog cannot load", async () => {
    mockFetch({ error: "denied" }, 403);
    renderBare(
      <I18nProvider initialLanguage="hu">
        <EventTypesWidget {...widgetProps([])} />
      </I18nProvider>,
    );
    expect(await screen.findByText(/Az eseménytípusok nem tölthetők be/)).toBeInTheDocument();
  });

  it("explains itself when the catalog cannot load", async () => {
    mockFetch({ error: "denied" }, 403);
    render(<EventTypesWidget {...widgetProps([])} />);
    expect(await screen.findByText(/could not be loaded/)).toBeInTheDocument();
  });
});
