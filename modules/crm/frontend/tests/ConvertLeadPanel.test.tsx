import { I18nProvider, useFeatureStore } from "@justerp/engine";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactElement } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ConvertLeadPanel } from "../src/ConvertLeadPanel.js";
// Side-effect import: registers the module catalog loaders (issue 254 §5),
// so these tests prove the real load path, not a stubbed one.
import "../src/index.js";

const LEAD = {
  id: "lead-1",
  name: "LEAD-00001",
  lead_name: "Ada Lovelace",
  company: "Analytical Engines",
  status: "New",
  converted_opportunity: null,
  converted_customer: null,
  converted_contact: null,
};

const CONVERTED = {
  lead: { id: "lead-1", name: "LEAD-00001" },
  opportunity: { id: "opp-1", name: "OPP-00001" },
  customer: { id: "cust-1", name: "CUST-00001" },
  contact: { id: "cont-1", name: "CONT-00001" },
};

function mockFetch(handler: (url: string, init?: RequestInit) => unknown): string[] {
  const calls: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn().mockImplementation((url: string, init?: RequestInit) => {
      calls.push(`${init?.method ?? "GET"} ${url}`);
      const payload = handler(url, init);
      const status = typeof payload === "number" ? payload : 200;
      const body = typeof payload === "number" ? {} : payload;
      return Promise.resolve(Response.json(body, { status }));
    }),
  );
  return calls;
}

/** Render the panel under the real i18n provider (async catalog load). */
function renderPanel(element: ReactElement): ReturnType<typeof render> {
  return render(<I18nProvider initialLanguage="en">{element}</I18nProvider>);
}

function allowFeature(): void {
  useFeatureStore.setState({ availableIds: ["crm.lead_conversion"] });
}

beforeEach(() => {
  vi.unstubAllGlobals();
  useFeatureStore.setState({ availableIds: null });
});

describe("ConvertLeadPanel", () => {
  it("renders nothing for other entities", () => {
    allowFeature();
    mockFetch(() => LEAD);
    const { container } = renderPanel(
      <ConvertLeadPanel entity="crm.Customer" documentId="lead-1" />,
    );
    expect(container).toBeEmptyDOMElement();
  });

  it("renders nothing while the feature is unavailable", () => {
    mockFetch(() => LEAD);
    const { container } = renderPanel(<ConvertLeadPanel entity="crm.Lead" documentId="lead-1" />);
    expect(container).toBeEmptyDOMElement();
  });

  it("converts the lead and reports the created opportunity", async () => {
    allowFeature();
    const calls = mockFetch((url, init) => (init?.method === "POST" ? CONVERTED : LEAD));
    renderPanel(<ConvertLeadPanel entity="crm.Lead" documentId="lead-1" />);
    fireEvent.click(await screen.findByText("Convert to opportunity"));
    await waitFor(() => expect(calls).toContain("POST /api/v1/m/crm/leads/lead-1/convert"));
    const post = vi.mocked(fetch).mock.calls.find(([, init]) => init?.method === "POST");
    expect(new Headers(post?.[1]?.headers).get("Idempotency-Key")).toBeTruthy();
    expect(await screen.findByText(/OPP-00001/)).toBeInTheDocument();
  });

  it("shows the converted state without a button", async () => {
    allowFeature();
    mockFetch(() => ({ ...LEAD, converted_opportunity: "opp-1" }));
    renderPanel(<ConvertLeadPanel entity="crm.Lead" documentId="lead-1" />);
    expect(await screen.findByText(/already converted/)).toBeInTheDocument();
    expect(screen.queryByText("Convert to opportunity")).not.toBeInTheDocument();
  });

  it("reports a 409 from the convert call", async () => {
    allowFeature();
    mockFetch(() => LEAD);
    vi.mocked(fetch).mockImplementation((_url, init) =>
      Promise.resolve(
        init?.method === "POST"
          ? Response.json(
              { title: "Conflict", detail: "LEAD-00001 is already converted" },
              { status: 409 },
            )
          : Response.json(LEAD),
      ),
    );
    renderPanel(<ConvertLeadPanel entity="crm.Lead" documentId="lead-1" />);
    fireEvent.click(await screen.findByText("Convert to opportunity"));
    expect(await screen.findByRole("alert")).toHaveTextContent(/already converted/);
  });
});
