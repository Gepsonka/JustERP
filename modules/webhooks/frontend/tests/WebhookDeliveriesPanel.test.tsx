import { I18nProvider } from "@justerp/engine";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactElement } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { WebhookDeliveriesPanel } from "../src/WebhookDeliveriesPanel.js";
import "../src/index.js";

function renderPanel(panel: ReactElement): ReturnType<typeof render> {
  return render(<I18nProvider initialLanguage="en">{panel}</I18nProvider>);
}

const DELIVERIES = {
  secret_configured: true,
  deliveries: [
    {
      delivery_id: "d1",
      event_id: "e1",
      event_type: "crm.Customer.created",
      status: "failed",
      attempts: 2,
      next_attempt_at: null,
      last_status_code: 500,
      last_error: "unexpected HTTP 500",
      created_at: new Date().toISOString(),
      emptied_at: null,
      updated_at: new Date().toISOString(),
    },
    {
      delivery_id: "d2",
      event_id: "e2",
      event_type: "crm.Customer.created",
      status: "succeeded",
      attempts: 1,
      next_attempt_at: null,
      last_status_code: 200,
      last_error: null,
      created_at: new Date().toISOString(),
      emptied_at: null,
      updated_at: new Date().toISOString(),
    },
  ],
};

function mockFetch(handler: (url: string, init?: RequestInit) => unknown): void {
  vi.stubGlobal(
    "fetch",
    vi.fn().mockImplementation((url: string, init?: RequestInit) => {
      fetchCalls.push(`${init?.method ?? "GET"} ${url}`);
      return Promise.resolve({
        ok: true,
        status: 200,
        json: () => Promise.resolve(handler(url, init)),
      });
    }),
  );
}

let fetchCalls: string[] = [];

beforeEach(() => {
  vi.unstubAllGlobals();
  fetchCalls = [];
});

describe("WebhookDeliveriesPanel", () => {
  it("renders nothing for other entities", () => {
    const { container } = renderPanel(
      <WebhookDeliveriesPanel entity="crm.Customer" documentId="x" />,
    );
    expect(container).toBeEmptyDOMElement();
  });

  it("has a Hungarian text for every delivery status", async () => {
    const [failed] = DELIVERIES.deliveries;
    mockFetch(() => ({
      ...DELIVERIES,
      deliveries: ["pending", "failed", "succeeded", "dead"].map((status) => ({
        ...failed,
        delivery_id: status,
        status,
      })),
    }));
    render(
      <I18nProvider initialLanguage="hu">
        <WebhookDeliveriesPanel entity="webhooks.WebhookSubscription" documentId="s1" />
      </I18nProvider>,
    );
    for (const text of ["függőben", "sikertelen", "sikeres", "végleg sikertelen"]) {
      expect(await screen.findByText(text)).toBeInTheDocument();
    }
  });

  it("says it all in Hungarian", async () => {
    mockFetch(() => DELIVERIES);
    render(
      <I18nProvider initialLanguage="hu">
        <WebhookDeliveriesPanel entity="webhooks.WebhookSubscription" documentId="s1" />
      </I18nProvider>,
    );
    expect(await screen.findByText("sikertelen")).toBeInTheDocument();
    expect(screen.getByText("sikeres")).toBeInTheDocument();
    expect(screen.getByText("Webhook-kézbesítések")).toBeInTheDocument();
    expect(screen.getByText(/2 próbálkozás/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Tesztesemény küldése" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Titok cseréje" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Újraküldés" })).toBeInTheDocument();
  });

  it("lists deliveries with status, attempts and response code", async () => {
    mockFetch(() => DELIVERIES);
    renderPanel(<WebhookDeliveriesPanel entity="webhooks.WebhookSubscription" documentId="s1" />);
    expect((await screen.findAllByText("crm.Customer.created")).length).toBe(2);
    expect(screen.getByText("failed")).toBeInTheDocument();
    expect(screen.getByText("succeeded")).toBeInTheDocument();
    expect(screen.getByText(/· HTTP 500/)).toBeInTheDocument();
    expect(screen.getByText("unexpected HTTP 500")).toBeInTheDocument();
  });

  it("redelivers a failed delivery and reloads the log", async () => {
    mockFetch(() => DELIVERIES);
    renderPanel(<WebhookDeliveriesPanel entity="webhooks.WebhookSubscription" documentId="s1" />);
    fireEvent.click(await screen.findByText("Redeliver"));
    await waitFor(() =>
      expect(fetchCalls).toContain("POST /api/v1/webhooks/deliveries/d1/redeliver"),
    );
  });

  it("says that the content is gone instead of offering to send it again", async () => {
    const [failed] = DELIVERIES.deliveries;
    const emptied = { ...failed, status: "dead", last_error: null, emptied_at: "2026-12-27" };
    mockFetch(() => ({ ...DELIVERIES, deliveries: [emptied] }));
    render(
      <I18nProvider>
        <WebhookDeliveriesPanel entity="webhooks.WebhookSubscription" documentId="s1" />
      </I18nProvider>,
    );
    expect(await screen.findByText(/^The content was removed/)).toBeInTheDocument();
    expect(screen.queryByText("Redeliver")).not.toBeInTheDocument();
  });

  it("shows why the server refused and what the delivery is like now", async () => {
    const detail = "The content of this delivery was removed, so it cannot be sent again";
    const [failed] = DELIVERIES.deliveries;
    let gone = false;
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation((_url: string, init?: RequestInit) => {
        if (init?.method === "POST") {
          gone = true;
          return Promise.resolve(Response.json({ detail }, { status: 409 }));
        }
        const delivery = { ...failed, emptied_at: gone ? "2026-12-27" : null };
        return Promise.resolve(Response.json({ ...DELIVERIES, deliveries: [delivery] }));
      }),
    );
    render(
      <I18nProvider>
        <WebhookDeliveriesPanel entity="webhooks.WebhookSubscription" documentId="s1" />
      </I18nProvider>,
    );
    fireEvent.click(await screen.findByText("Redeliver"));
    expect(await screen.findByRole("alert")).toHaveTextContent(detail);
    expect(screen.queryByText("Redeliver")).not.toBeInTheDocument();
  });

  it("sends a test event from the panel", async () => {
    mockFetch((url) =>
      url.endsWith("/secret/rotate") ? { secret: "x" } : { ...DELIVERIES, deliveries: [] },
    );
    renderPanel(<WebhookDeliveriesPanel entity="webhooks.WebhookSubscription" documentId="s1" />);
    fireEvent.click(await screen.findByText("Send test event"));
    await waitFor(() =>
      expect(fetchCalls).toContain("POST /api/v1/webhooks/subscriptions/s1/test"),
    );
  });

  it("shows a rotated secret once with a copy affordance", async () => {
    mockFetch((url) => (url.endsWith("/secret/rotate") ? { secret: "whsec_abc" } : DELIVERIES));
    Object.assign(navigator, {
      clipboard: { writeText: vi.fn().mockResolvedValue(undefined) },
    });
    renderPanel(<WebhookDeliveriesPanel entity="webhooks.WebhookSubscription" documentId="s1" />);
    fireEvent.click(await screen.findByText("Rotate secret"));
    expect(await screen.findByText("whsec_abc")).toBeInTheDocument();
    expect(screen.getByText(/shown once/)).toBeInTheDocument();
  });

  it("offers nothing that needs the server's key when there is none", async () => {
    mockFetch(() => ({
      ...DELIVERIES,
      server_key: "missing",
      secret_configured: false,
      deliveries: [],
    }));
    render(
      <I18nProvider initialLanguage="en">
        <WebhookDeliveriesPanel entity="webhooks.WebhookSubscription" documentId="s1" />
      </I18nProvider>,
    );
    expect(await screen.findByText(/JUSTERP_WEBHOOK_SECRET_KEY is not set/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Send test event" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Provision secret" })).toBeDisabled();
    expect(screen.queryByText(/No signing secret yet/)).toBeNull();
  });

  it("asks for a new secret when the server's key was changed", async () => {
    mockFetch(() => ({ ...DELIVERIES, server_key: "set", secret_readable: false }));
    render(
      <I18nProvider initialLanguage="en">
        <WebhookDeliveriesPanel entity="webhooks.WebhookSubscription" documentId="s1" />
      </I18nProvider>,
    );
    expect(await screen.findByText(/stored with another server key/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Send test event" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Rotate secret" })).toBeEnabled();
  });

  it("asks for a secret when none is provisioned", async () => {
    mockFetch(() => ({ ...DELIVERIES, secret_configured: false, deliveries: [] }));
    renderPanel(<WebhookDeliveriesPanel entity="webhooks.WebhookSubscription" documentId="s1" />);
    expect(await screen.findByText("Provision secret")).toBeInTheDocument();
  });
});
