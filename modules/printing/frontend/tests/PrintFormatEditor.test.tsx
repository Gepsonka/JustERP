import { I18nProvider } from "@justerp/engine";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { PrintFormatEditor } from "../src/PrintFormatEditor.js";

const FORMAT = {
  id: "fmt-1",
  name: "PRINTF-Std",
  entity: "crm.Customer",
  title: "Standard Customer",
  template: "<h1>{{ doc.customer_name }}</h1>",
  header_html: "",
  footer_html: "",
  header_first_page_html: "",
  footer_first_page_html: "",
  paper_size: "A4",
  orientation: "portrait",
  margin_top_mm: 15,
  margin_bottom_mm: 15,
  margin_left_mm: 15,
  margin_right_mm: 15,
  custom_width_mm: null,
  custom_height_mm: null,
  show_page_numbers: true,
  show_watermark: true,
  is_default: true,
  disabled: false,
  is_system: true,
  template_version: 2,
};

function installFetch(): {
  calls: { url: string; init: RequestInit | undefined }[];
  patchBody: () => unknown;
} {
  const calls: { url: string; init: RequestInit | undefined }[] = [];
  const json = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), {
      status,
      headers: { "content-type": "application/json" },
    });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url, init });
      if (url === "/api/v1/m/printing/formats/fmt-1") return json(FORMAT);
      if (url === "/api/v1/m/printing/formats/fields?entity=crm.Customer") {
        return json([
          { name: "customer_name", label: "Customer name", type: "data" },
          { name: "status", label: "Status", type: "select" },
        ]);
      }
      if (url === "/api/v1/m/printing/formats/fmt-1/preview") {
        return json({ html: "<h1>Acme</h1>", content_security_policy: "default-src 'none'" });
      }
      if (url === "/api/v1/m/printing/formats/fmt-1/versions") {
        return json([
          {
            version: 2,
            title: "Standard Customer",
            template: "<h1>v2</h1>",
            paper_size: "A4",
            orientation: "portrait",
          },
          {
            version: 1,
            title: "Standard Customer",
            template: "<h1>v1</h1>",
            paper_size: "A4",
            orientation: "portrait",
          },
        ]);
      }
      if (url === "/api/v1/m/printing/formats/fmt-1") return json(FORMAT);
      return json({ title: "not found" }, 404);
    }),
  );
  return {
    calls,
    patchBody: () => {
      const patch = calls.find((call) => call.init?.method === "PATCH");
      // eslint-disable-next-line @typescript-eslint/no-base-to-string -- the value is a JSON scalar at runtime; String() is the intended conversion
      return patch ? (JSON.parse(String(patch.init?.body)) as unknown) : null;
    },
  };
}

function renderEditor(): void {
  render(
    <I18nProvider initialLanguage="en">
      <MemoryRouter initialEntries={["/printing/formats/fmt-1"]}>
        <Routes>
          <Route path="/printing/formats/:formatId" element={<PrintFormatEditor />} />
        </Routes>
      </MemoryRouter>
    </I18nProvider>,
  );
}

describe("PrintFormatEditor", () => {
  beforeEach(() => {
    vi.unstubAllGlobals();
  });

  afterEach(() => {
    cleanup();
  });

  it("loads the format and shows a sandboxed live preview", async () => {
    installFetch();
    renderEditor();
    expect(await screen.findByRole("heading", { name: /Standard Customer/ })).toBeInTheDocument();
    expect(screen.getByText("Module format")).toBeInTheDocument();
    const template = screen.getByLabelText("Jinja HTML template");
    expect(template).toHaveValue("<h1>{{ doc.customer_name }}</h1>");

    const frame = await screen.findByTitle<HTMLIFrameElement>("Print preview", undefined, {
      timeout: 5000,
    });
    await waitFor(() => expect(frame.getAttribute("srcdoc")).toContain("<h1>Acme</h1>"));
    expect(frame.getAttribute("sandbox")).toBe("");
  });

  it("inserts field variables and saves the template", async () => {
    const { patchBody } = installFetch();
    const user = userEvent.setup();
    renderEditor();
    await screen.findByRole("heading", { name: /Standard Customer/ });

    await user.click(screen.getByRole("button", { name: "customer_name" }));
    expect(screen.getByLabelText("Jinja HTML template")).toHaveValue(
      "<h1>{{ doc.customer_name }}</h1>{{ doc.customer_name }}",
    );

    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(patchBody()).not.toBeNull());
    expect(patchBody()).toMatchObject({
      title: "Standard Customer",
      template: expect.stringContaining("{{ doc.customer_name }}"),
      paper_size: "A4",
    });
    expect(await screen.findByText(/Saved at/)).toBeInTheDocument();
  });

  it("gives up a preview when it asks for another, and when the page closes", async () => {
    installFetch();
    const answered = globalThis.fetch;
    const previews: AbortSignal[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn((url: string, init?: RequestInit) => {
        const signal = init?.signal;
        if (!url.endsWith("/preview") || !signal) return answered(url, init);
        previews.push(signal);
        return new Promise<Response>((_answer, refuse) => {
          signal.addEventListener("abort", () => {
            refuse(new DOMException("Aborted", "AbortError"));
          });
        });
      }),
    );
    const user = userEvent.setup();
    renderEditor();
    await screen.findByRole("heading", { name: /Standard Customer/ });

    await user.click(screen.getByRole("button", { name: /Refresh/ }));
    await user.click(screen.getByRole("button", { name: /Refresh/ }));
    expect(previews.length).toBeGreaterThanOrEqual(2);
    expect(previews.at(-2)?.aborted).toBe(true);
    expect(previews.at(-1)?.aborted).toBe(false);
    expect(screen.queryByText(/Preview failed/)).not.toBeInTheDocument();

    cleanup();
    expect(previews.at(-1)?.aborted).toBe(true);
  });

  it("shows a forbidden save instead of failing silently", async () => {
    installFetch();
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (url === "/api/v1/m/printing/formats/fmt-1" && init?.method === "PATCH") {
          return new Response(JSON.stringify({ title: "forbidden" }), { status: 403 });
        }
        if (url === "/api/v1/m/printing/formats/fmt-1") {
          return new Response(JSON.stringify(FORMAT), { status: 200 });
        }
        if (url === "/api/v1/m/printing/formats/fields?entity=crm.Customer") {
          return new Response("[]", { status: 200 });
        }
        if (url.endsWith("/preview")) {
          return new Response(JSON.stringify({ html: "<p>x</p>" }), { status: 200 });
        }
        return new Response(JSON.stringify({ title: "forbidden" }), { status: 403 });
      }),
    );
    const user = userEvent.setup();
    renderEditor();
    await screen.findByRole("heading", { name: /Standard Customer/ });
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("forbidden");

    // The preview that follows an edit succeeds; the change is still not saved.
    const previews = (): number =>
      vi.mocked(fetch).mock.calls.filter(([url]) => (url as string).endsWith("/preview")).length;
    const before = previews();
    await user.type(screen.getByLabelText("Title"), "!");
    await waitFor(() => expect(previews()).toBeGreaterThan(before), { timeout: 5000 });
    await waitFor(() =>
      expect(screen.getByTitle("Print preview").getAttribute("srcdoc")).toContain("<p>x</p>"),
    );
    expect(screen.getByRole("alert")).toHaveTextContent("forbidden");
  });

  it("sends the default only when it was changed here", async () => {
    const { calls } = installFetch();
    const bodies = (): Record<string, unknown>[] =>
      calls
        .filter((call) => call.init?.method === "PATCH")
        .map((call) => JSON.parse(call.init?.body as string) as Record<string, unknown>);
    const user = userEvent.setup();
    renderEditor();
    await screen.findByRole("heading", { name: /Standard Customer/ });

    // An old tab: another format may have become the default in the meantime.
    await user.click(screen.getByRole("button", { name: "Save" }));
    await screen.findByText(/Saved at/);
    expect(bodies()[0]).not.toHaveProperty("is_default");

    await user.click(screen.getByRole("checkbox", { name: /default/i }));
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(bodies()).toHaveLength(2));
    expect(bodies()[1]).toHaveProperty("is_default", false);
  });
});
