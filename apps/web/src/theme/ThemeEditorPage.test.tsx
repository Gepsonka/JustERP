import { I18nProvider, useSessionStore } from "@justerp/engine";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { delay, http, HttpResponse } from "msw";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { server } from "../test/msw/server.js";
import { testI18nMessages } from "../test/render.js";
import { ThemeEditorPage } from "./ThemeEditorPage.js";

const ADMIN = { tenantId: "tenant-1", userId: "user-1", roles: ["Tenant Admin"] as string[] };

const DEFAULT_THEME = {
  id: "justerp",
  name: "JustERP",
  override: null,
  css: ":root{--color-primary:#0b6168;}",
  etag: '"editor-v1"',
};

function stubThemeBackend(handlers?: {
  onPut?: (body: Record<string, unknown>) => Record<string, unknown>;
  companies?: { id: string; name: string; company_name: string }[];
}): { seenPut: () => Record<string, unknown> | null } {
  let seen: Record<string, unknown> | null = null;
  let storedLogo: Record<string, unknown> | null = null;
  const logoMeta = () => ({
    media_type: "image/png",
    byte_size: 8,
    updated_at: new Date().toISOString(),
    url: "/api/v1/meta/branding/logo/content",
  });
  server.use(
    http.get("/api/v1/meta/theme", () => HttpResponse.json(DEFAULT_THEME)),
    http.get("/api/v1/resource/core.Company", () =>
      HttpResponse.json({ items: handlers?.companies ?? [], next_cursor: null }),
    ),
    http.get("/api/v1/meta/branding", () => HttpResponse.json({ logo: storedLogo, favicon: null })),
    http.get("/api/v1/meta/branding/companies/:id", ({ params }) =>
      HttpResponse.json({
        company_id: params.id,
        company: { logo: null, favicon: null },
        tenant: { logo: storedLogo, favicon: null },
      }),
    ),
    http.put("/api/v1/meta/branding/logo", () => {
      storedLogo = logoMeta();
      return HttpResponse.json(storedLogo);
    }),
    http.get("/api/v1/meta/branding/logo/content", () =>
      HttpResponse.arrayBuffer(new Uint8Array([137, 80, 78, 71]).buffer, {
        headers: { "content-type": "image/png" },
      }),
    ),
    http.put("/api/v1/meta/branding/companies/:id/logo", async ({ params }) => {
      storedLogo = logoMeta();
      return HttpResponse.json({
        ...storedLogo,
        url: `/api/v1/meta/branding/companies/${String(params.id)}/logo/content`,
      });
    }),
    http.delete("/api/v1/meta/branding/logo", () => {
      storedLogo = null;
      return new HttpResponse(null, { status: 204 });
    }),
    http.delete(
      "/api/v1/meta/branding/companies/:id/logo",
      () => new HttpResponse(null, { status: 204 }),
    ),
    http.put("/api/v1/meta/theme", async ({ request }) => {
      seen = (await request.json()) as Record<string, unknown>;
      if (handlers?.onPut) return HttpResponse.json(handlers.onPut(seen));
      return HttpResponse.json({
        id: "acme",
        name: "Acme",
        override: seen,
        css: ":root-saved{}",
        etag: '"editor-v2"',
      });
    }),
    http.delete("/api/v1/meta/theme", () => new HttpResponse(null, { status: 204 })),
  );
  return { seenPut: () => seen };
}

function renderEditor(): ReturnType<typeof render> {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <I18nProvider initialLanguage="en" initialMessages={testI18nMessages()}>
        <MemoryRouter>
          <ThemeEditorPage />
        </MemoryRouter>
      </I18nProvider>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  document.getElementById("justerp-theme-preview")?.remove();
});

describe("ThemeEditorPage", () => {
  it("refuses non-admin users", () => {
    useSessionStore.getState().setSession({ tenantId: "tenant-1", userId: "user-1" });
    renderEditor();

    expect(screen.getByRole("alert", { name: "Theme editor unavailable" })).toBeInTheDocument();
  });

  it("loads the editor and previews both modes", async () => {
    useSessionStore.getState().setSession(ADMIN);
    stubThemeBackend();
    renderEditor();

    expect(await screen.findByRole("region", { name: "light mode preview" })).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "dark mode preview" })).toBeInTheDocument();
  });

  it("applies a primary-color change to the live preview and saves it", async () => {
    useSessionStore.getState().setSession(ADMIN);
    const { seenPut } = stubThemeBackend();
    const user = userEvent.setup();
    renderEditor();
    expect(await screen.findByRole("region", { name: "light mode preview" })).toBeInTheDocument();

    const hex = screen.getByLabelText("primary light value (hex or {alias})");
    await user.clear(hex);
    await user.type(hex, "#8a2be2");

    await waitFor(() => {
      const preview = document.getElementById("justerp-theme-preview");
      expect(preview?.textContent).toContain("#8a2be2");
    });

    const save = screen.getByRole("button", { name: "Save theme" });
    expect(save).toBeEnabled();
    await user.click(save);

    await waitFor(() => expect(seenPut()).not.toBeNull());
    expect(seenPut()).toMatchObject({
      extends: "justerp",
      colors: { primary: { light: "#8a2be2" } },
    });
  });

  it("shows each grammar violation and blocks Save", async () => {
    useSessionStore.getState().setSession(ADMIN);
    stubThemeBackend();
    const user = userEvent.setup();
    renderEditor();
    expect(await screen.findByRole("region", { name: "light mode preview" })).toBeInTheDocument();

    const hex = screen.getByLabelText("primary light value (hex or {alias})");
    await user.clear(hex);
    await user.type(hex, "expression(alert(1))");

    const issue = await screen.findByText(/colors\.primary\.light/);
    expect(issue).toHaveAttribute("role", "alert");
    expect(screen.getByRole("button", { name: "Save theme" })).toBeDisabled();
  });

  it("lists a failing contrast pair, suggests a fix, and unblocks Save", async () => {
    useSessionStore.getState().setSession(ADMIN);
    stubThemeBackend();
    const user = userEvent.setup();
    renderEditor();
    expect(await screen.findByRole("region", { name: "light mode preview" })).toBeInTheDocument();

    // Pale primary on pale aliased grounds fails the ring/chart pairs.
    const hex = screen.getByLabelText("primary light value (hex or {alias})");
    await user.clear(hex);
    await user.type(hex, "#eeeeee");

    // One suggestion button per failing pair; each fix repaints until none fail.
    const found = await screen.findAllByRole("button", { name: /Use #/ });
    expect(found.length).toBeGreaterThan(0);
    expect(screen.getByRole("button", { name: "Save theme" })).toBeDisabled();

    for (let i = 0; i < 10; i++) {
      const buttons = screen.queryAllByRole("button", { name: /Use #/ });
      if (buttons.length === 0) break;
      const next = buttons[0];
      if (next === undefined) break;
      await user.click(next);
    }
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: /Use #/ })).not.toBeInTheDocument(),
    );
    expect(screen.getByRole("button", { name: "Save theme" })).toBeEnabled();
  });

  it("resets one token without touching the rest", async () => {
    useSessionStore.getState().setSession(ADMIN);
    stubThemeBackend();
    const user = userEvent.setup();
    renderEditor();
    expect(await screen.findByRole("region", { name: "light mode preview" })).toBeInTheDocument();

    const primary = screen.getByLabelText("primary light value (hex or {alias})");
    await user.clear(primary);
    await user.type(primary, "#8a2be2");
    await waitFor(() => expect(screen.getByRole("button", { name: "Save theme" })).toBeEnabled());

    await user.click(screen.getByRole("button", { name: "Reset primary to the default" }));
    expect((primary as HTMLInputElement).value).toBe("");
    expect(screen.getByRole("button", { name: "Save theme" })).toBeEnabled();
  });

  it("shows server-side issues together when the save is rejected", async () => {
    useSessionStore.getState().setSession(ADMIN);
    stubThemeBackend({
      onPut: () => {
        // eslint-disable-next-line @typescript-eslint/only-throw-error -- MSW resolvers throw a Response to short-circuit a handler
        throw HttpResponse.json(
          {
            errors: [
              { field: "colors.nope", message: "rejected" },
              { field: "extends", message: "rejected" },
            ],
          },
          { status: 400 },
        );
      },
    });
    const user = userEvent.setup();
    renderEditor();
    expect(await screen.findByRole("region", { name: "light mode preview" })).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Save theme" }));

    expect(await screen.findByRole("heading", { name: "Server validation" })).toBeInTheDocument();
    expect(await screen.findByText(/colors\.nope/)).toBeInTheDocument();
    expect(await screen.findByText(/^extends/)).toBeInTheDocument();
  });

  it("imports a JSON export and exports the draft back out", async () => {
    useSessionStore.getState().setSession(ADMIN);
    stubThemeBackend();
    const user = userEvent.setup();
    renderEditor();
    expect(await screen.findByRole("region", { name: "light mode preview" })).toBeInTheDocument();

    const payload = JSON.stringify({
      id: "imported",
      name: "Imported",
      extends: "justerp",
      colors: { highlight: { light: "#8a2be2" } },
    });
    const importInput = document.querySelector(
      '#theme-import-file[type="file"]',
    ) as HTMLInputElement;
    expect(importInput).not.toBeNull();
    await user.upload(importInput, new File([payload], "theme.json", { type: "application/json" }));
    await waitFor(() =>
      expect(screen.getByLabelText("highlight light value (hex or {alias})")).toHaveValue(
        "#8a2be2",
      ),
    );

    // jsdom ships neither URL.createObjectURL nor a downloading anchor:
    // stub both at the prototype level and record what the page asked for.
    const clicks: { href: string; download: string }[] = [];
    const originalClick = HTMLAnchorElement.prototype.click;
    const originalCreate = URL.createObjectURL;
    const originalRevoke = URL.revokeObjectURL;
    HTMLAnchorElement.prototype.click = function (this: HTMLAnchorElement) {
      clicks.push({ href: this.href, download: this.download });
    };
    URL.createObjectURL = () => "blob:export";
    URL.revokeObjectURL = () => {};
    try {
      await user.click(screen.getByRole("button", { name: "Export" }));
    } finally {
      HTMLAnchorElement.prototype.click = originalClick;
      URL.createObjectURL = originalCreate;
      URL.revokeObjectURL = originalRevoke;
    }
    expect(clicks).toHaveLength(1);
    expect(clicks[0]?.download).toMatch(/theme.*\.json/);
  });

  it("edits a company layer over the tenant theme", async () => {
    useSessionStore.getState().setSession(ADMIN);
    let seenCompanyPut: Record<string, unknown> | null = null;
    stubThemeBackend({
      companies: [{ id: "company-1", name: "berlin", company_name: "Berlin" }],
    });
    server.use(
      http.get("/api/v1/meta/theme", () =>
        HttpResponse.json({
          ...DEFAULT_THEME,
          override: { extends: "justerp", colors: { primary: { light: "#1d4f91" } } },
        }),
      ),
      http.get("/api/v1/meta/theme/companies/:id", () =>
        HttpResponse.json({
          id: "acme",
          name: "Acme",
          override: { extends: "justerp", colors: { primary: { light: "#1d4f91" } } },
          company_layer: null,
          company_id: "company-1",
          css: ":root-company{}",
          etag: '"company-v1"',
        }),
      ),
      http.put("/api/v1/meta/theme/companies/:id", async ({ request }) => {
        seenCompanyPut = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json({
          id: "acme",
          name: "Acme",
          override: seenCompanyPut,
          company_layer: seenCompanyPut,
          company_id: "company-1",
          css: ":root-company-saved{}",
          etag: '"company-v2"',
        });
      }),
      http.delete(
        "/api/v1/meta/theme/companies/:id",
        () => new HttpResponse(null, { status: 204 }),
      ),
    );
    const user = userEvent.setup();
    renderEditor();
    expect(await screen.findByRole("region", { name: "light mode preview" })).toBeInTheDocument();

    // The company scope appears once the company list loads.
    // shadcn Select is a button + listbox, not a native select.
    await user.click(await screen.findByRole("combobox", { name: "Scope" }));
    await user.click(await screen.findByRole("option", { name: "Berlin" }));

    // The layer hint names the company; the tenant primary shows through.
    expect(await screen.findByText(/Editing the Berlin layer/)).toBeInTheDocument();
    await waitFor(() => {
      const preview = document.getElementById("justerp-theme-preview");
      expect(preview?.textContent).toContain("#1d4f91");
    });

    const sidebar = screen.getByLabelText("sidebar light value (hex or {alias})");
    await user.clear(sidebar);
    await user.type(sidebar, "#101010");
    await user.click(screen.getByRole("button", { name: "Save theme" }));

    await waitFor(() => expect(seenCompanyPut).not.toBeNull());
    // Only the changed company token is sent — the tenant layer stays put.
    expect(seenCompanyPut).toMatchObject({
      extends: "justerp",
      colors: { sidebar: { light: "#101010" } },
    });
    expect(seenCompanyPut).not.toHaveProperty(["colors", "primary"]);
  });

  it("uploads and removes the tenant logo", async () => {
    useSessionStore.getState().setSession(ADMIN);
    stubThemeBackend();
    let counter = 0;
    vi.stubGlobal(
      "URL",
      Object.assign(URL, {
        createObjectURL: vi.fn(() => `blob:mock-${(counter += 1)}`),
        revokeObjectURL: vi.fn(),
      }),
    );
    try {
      const user = userEvent.setup();
      renderEditor();
      expect(await screen.findByRole("region", { name: "light mode preview" })).toBeInTheDocument();

      const fileInput = document.querySelector('#theme-logo-file[type="file"]') as HTMLInputElement;
      expect(fileInput).not.toBeNull();
      await user.upload(
        fileInput,
        new File(["\x89PNG\r\n\x1a\n01234567"], "logo.png", { type: "image/png" }),
      );

      // The uploaded file previews as a blob URL once the mutation settles
      // (the preview image is presentational: the tenant name next to it
      // carries the label).
      await waitFor(() => expect(document.querySelector('img[src^="blob:"]')).not.toBeNull());

      await user.click(screen.getByRole("button", { name: "Remove logo" }));
      await waitFor(() => expect(document.querySelector('img[src^="blob:"]')).toBeNull());
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("shows the load error with a retry when the first fetch fails", async () => {
    useSessionStore.getState().setSession(ADMIN);
    stubThemeBackend();
    server.use(http.get("/api/v1/meta/theme", () => new HttpResponse(null, { status: 500 })));
    renderEditor();

    expect(await screen.findByText("Could not load the tenant theme.")).toBeInTheDocument();
    expect(screen.queryByText(/Loading the tenant theme/)).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });

  it("never saves the previous scope's draft into the new scope during a switch", async () => {
    useSessionStore.getState().setSession(ADMIN);
    stubThemeBackend({
      companies: [{ id: "company-1", name: "berlin", company_name: "Berlin" }],
    });
    const writes: { scope: "tenant" | "company"; body: Record<string, unknown> }[] = [];
    // Hold the company document open until the wrong-scope save was attempted:
    // a fixed delay races the user-event steps on a slow machine.
    let releaseCompany: () => void = () => {};
    const companyDocument = new Promise<void>((resolve) => {
      releaseCompany = resolve;
    });
    server.use(
      http.get("/api/v1/meta/theme/companies/:id", async () => {
        await companyDocument;
        return HttpResponse.json({
          id: "acme",
          name: "Acme",
          override: null,
          company_layer: null,
          company_id: "company-1",
          css: ":root-company{}",
          etag: '"company-v1"',
        });
      }),
      http.put("/api/v1/meta/theme", async ({ request }) => {
        writes.push({ scope: "tenant", body: (await request.json()) as Record<string, unknown> });
        return HttpResponse.json({
          id: "acme",
          name: "Acme",
          override: {},
          css: ":root-tenant-saved{}",
          etag: '"tenant-v2"',
        });
      }),
      http.put("/api/v1/meta/theme/companies/:id", async ({ request }) => {
        writes.push({ scope: "company", body: (await request.json()) as Record<string, unknown> });
        return HttpResponse.json({
          id: "acme",
          name: "Acme",
          override: {},
          company_layer: {} as Record<string, unknown>,
          company_id: "company-1",
          css: ":root-company-saved{}",
          etag: '"company-v2"',
        });
      }),
    );
    const user = userEvent.setup();
    renderEditor();
    expect(await screen.findByRole("region", { name: "light mode preview" })).toBeInTheDocument();

    // Edit the tenant draft, then switch scope to Berlin...
    const hex = screen.getByLabelText("primary light value (hex or {alias})");
    await user.clear(hex);
    await user.type(hex, "#8a2be2");
    await user.click(await screen.findByRole("combobox", { name: "Scope" }));
    await user.click(await screen.findByRole("option", { name: "Berlin" }));
    // The draft is dirty, so the switch asks first; confirming starts the
    // load window with the stale tenant draft still mounted.
    await user.click(await screen.findByRole("button", { name: "Discard and switch" }));

    // ...and try to write during the load window: the toolbar is disabled,
    // so the stale tenant draft can never land in the Berlin layer.
    expect(await screen.findByText(/Loading the tenant theme/)).toBeInTheDocument();
    const save = screen.getByRole("button", { name: "Save theme" });
    expect(save).toBeDisabled();
    expect(screen.getByRole("button", { name: "Import theme JSON" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Reset to default" })).toBeDisabled();
    await user.click(save);
    expect(writes).toEqual([]);
    releaseCompany();

    // Once Berlin's document lands the switch completes and a save goes to
    // the company scope with the company draft (no tenant colors).
    await waitFor(() =>
      expect(screen.queryByText(/Loading the tenant theme/)).not.toBeInTheDocument(),
    );
    expect(screen.getByRole("button", { name: "Save theme" })).toBeEnabled();
    await user.click(screen.getByRole("button", { name: "Save theme" }));
    await waitFor(() => expect(writes.length).toBe(1));
    expect(writes[0]?.scope).toBe("company");
    expect(JSON.stringify(writes[0]?.body)).not.toContain("#8a2be2");
  });

  it("keeps the editor mounted on scope change and confirms before discarding a dirty draft", async () => {
    useSessionStore.getState().setSession(ADMIN);
    stubThemeBackend({
      companies: [{ id: "company-1", name: "berlin", company_name: "Berlin" }],
    });
    server.use(
      // Slow enough to observe the loading window: the editor must stay
      // mounted (focus on the scope control) while the new key loads.
      http.get("/api/v1/meta/theme/companies/:id", async () => {
        await delay(60);
        return HttpResponse.json({
          id: "acme",
          name: "Acme",
          override: { extends: "justerp", colors: { primary: "#1d4f91" } },
          company_layer: null,
          company_id: "company-1",
          css: ":root-company{}",
          etag: '"company-v1"',
        });
      }),
    );
    const user = userEvent.setup();
    renderEditor();
    expect(await screen.findByRole("region", { name: "light mode preview" })).toBeInTheDocument();

    // Clean switch needs no confirmation.
    await user.click(await screen.findByRole("combobox", { name: "Scope" }));
    await user.click(await screen.findByRole("option", { name: "Berlin" }));
    // While the new scope loads the editor (and its scope control) stays
    // mounted: no early return to the page-level loading branch.
    expect(screen.getByRole("region", { name: "light mode preview" })).toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: "Scope" })).toBeInTheDocument();
    expect(await screen.findByText(/Editing the Berlin layer/)).toBeInTheDocument();
    // Wait for the document to land (the loading status clears) before
    // editing: while it loads the grid is inert in a real browser.
    await waitFor(() =>
      expect(screen.queryByText(/Loading the tenant theme/)).not.toBeInTheDocument(),
    );
    // Focus returns to the scope control once the document lands.
    await waitFor(() => expect(screen.getByRole("combobox", { name: "Scope" })).toHaveFocus());
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();

    // Dirty the layer, then try to switch back: the editor asks first
    // and keeps the scope (and focus) until confirmed.
    const sidebar = screen.getByLabelText("sidebar light value (hex or {alias})");
    await user.clear(sidebar);
    await user.type(sidebar, "#101010");
    await user.click(screen.getByRole("combobox", { name: "Scope" }));
    await user.click(await screen.findByRole("option", { name: "Tenant \u2014 every company" }));
    expect(await screen.findByRole("alertdialog")).toBeInTheDocument();
    // The modal dialog hides the background editor from assistive tech
    // while open; the scope control is still mounted underneath (focus
    // returns to it on close).
    expect(screen.getByRole("button", { name: "Discard and switch" })).toBeInTheDocument();
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
    // Focus returns to the scope control (it never unmounted).
    // Still on the company scope with the draft intact, and focus back
    // on the scope control that never unmounted.
    expect(await screen.findByText(/Editing the Berlin layer/)).toBeInTheDocument();
    expect(sidebar).toHaveValue("#101010");
    expect(screen.getByRole("combobox", { name: "Scope" })).toHaveFocus();

    await user.click(screen.getByRole("combobox", { name: "Scope" }));
    await user.click(await screen.findByRole("option", { name: "Tenant \u2014 every company" }));
    await user.click(screen.getByRole("button", { name: "Discard and switch" }));
    await waitFor(() =>
      expect(screen.queryByText(/Editing the Berlin layer/)).not.toBeInTheDocument(),
    );
    expect(await screen.findByRole("region", { name: "light mode preview" })).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole("combobox", { name: "Scope" })).toHaveFocus());
  });
});
