import {
  useSessionStore,
  useUiStore,
  type DisableResult,
  type EnableResult,
  type ModuleDetail,
  type ModulePlan,
  type PlatformJob,
} from "@justerp/engine";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { Route, Routes } from "react-router-dom";
import { describe, expect, it } from "vitest";
import { server } from "../test/msw/server.js";
import { renderWithProviders } from "../test/render.js";
import { AppDetailPage } from "./AppDetailPage.js";

function detail(overrides: Partial<ModuleDetail> = {}): ModuleDetail {
  return {
    name: "crm",
    title: "CRM",
    application: true,
    category: "Sales",
    summary: "Track leads and opportunities",
    icon: "Users",
    installed: true,
    enabled: false,
    dependents: [],
    unmet_uses: [],
    description: "Full pipeline management for sales teams.",
    author: "JustERP",
    website: "https://example.com/crm",
    version: "1.4.0",
    depends: ["stock"],
    auto_install: false,
    demo: [],
    provides_entities: [{ key: "crm.Customer", label: "Customers" }],
    provides_roles: ["Sales User"],
    provides_features: ["crm.pipeline"],
    uses: [],
    ...overrides,
  };
}

const ENABLE_PREVIEW: EnableResult = {
  requested: "crm",
  to_enable: ["crm", "stock"],
  already_enabled: ["base"],
  applied: false,
};

const DISABLE_PREVIEW: DisableResult = {
  target: "stock",
  to_disable: ["stock", "crm"],
  unaffected: [],
  applied: false,
};

const UPGRADE_PREVIEW: ModulePlan = {
  module: "crm",
  to_install: ["crm", "stock"],
  already_installed: [],
  pending_migrations: { crm: 2 },
  applied: false,
};

function stubPlatform(): void {
  const job: PlatformJob = {
    id: "job-1",
    operation: "upgrade",
    module: "crm",
    state: "succeeded",
    progress: { step: "done" },
    log: "crm: done",
    error: null,
    requested_by: "user-1",
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    finished_at: "2026-01-01T00:00:00Z",
  };
  server.use(
    http.post("/api/v1/platform/modules/:name/:operation", async ({ request }) => {
      const url = new URL(request.url);
      if (url.searchParams.get("preview") === "true") {
        return HttpResponse.json(UPGRADE_PREVIEW);
      }
      return HttpResponse.json({ ...job, state: "queued" }, { status: 202 });
    }),
    http.get("/api/v1/platform/jobs/:id", () => HttpResponse.json(job)),
  );
}

function stubBackend(current: ModuleDetail, posted: PostedCall[]): void {
  server.use(
    http.get("/api/v1/modules/:name", ({ params }) => {
      if (params.name !== current.name) {
        return HttpResponse.json({ title: "Not found" }, { status: 404 });
      }
      return HttpResponse.json(current);
    }),
    http.post("/api/v1/modules/:name/enable", async ({ params, request }) => {
      const body = (await request.json()) as { preview?: boolean };
      posted.push({ url: String(params.name), body });
      if (body.preview === true) return HttpResponse.json(ENABLE_PREVIEW);
      return HttpResponse.json({ ...ENABLE_PREVIEW, applied: true });
    }),
    http.post("/api/v1/modules/:name/disable", async ({ params, request }) => {
      const body = (await request.json()) as { preview?: boolean; force?: boolean };
      posted.push({ url: String(params.name), body });
      if (body.preview === true) return HttpResponse.json(DISABLE_PREVIEW);
      return HttpResponse.json({ ...DISABLE_PREVIEW, applied: true });
    }),
  );
}

function renderDetail(name = "crm"): void {
  renderWithProviders(
    <Routes>
      <Route path="/apps/:name" element={<AppDetailPage />} />
    </Routes>,
    { route: `/apps/${name}` },
  );
}

interface PostedCall {
  url: string;
  body: unknown;
}

function asAdmin(): void {
  useSessionStore.getState().setSession({
    tenantId: "tenant-1",
    userId: "user-1",
    email: "admin@example.com",
    accessToken: "token",
    roles: ["Tenant Admin"],
  });
}

function asPlatformAdmin(): void {
  useSessionStore.getState().setSession({
    tenantId: "tenant-1",
    userId: "user-1",
    email: "operator@example.com",
    accessToken: "token",
    roles: ["Tenant Admin"],
    platformAdmin: true,
  });
}

function successToasts(): string[] {
  return useUiStore
    .getState()
    .toasts.filter((item) => item.variant === "success")
    .map((item) => item.title);
}

describe("AppDetailPage", () => {
  it("renders description, version, dependencies and state", async () => {
    stubBackend(detail(), []);
    renderDetail();

    expect(await screen.findByRole("heading", { name: "CRM" })).toBeVisible();
    expect(screen.getByText("Full pipeline management for sales teams.")).toBeVisible();
    expect(screen.getByText("1.4.0")).toBeVisible();
    expect(screen.getByText("stock")).toBeVisible();
    expect(screen.getByText("Disabled")).toBeVisible();
    expect(screen.getByText("https://example.com/crm")).toBeVisible();
    expect(screen.getByRole("link", { name: "← Back to Apps" })).toHaveAttribute("href", "/apps");
  });

  it("renders provided entities and roles with labels", async () => {
    stubBackend(detail(), []);
    renderDetail();

    expect(await screen.findByText("Provides")).toBeVisible();
    expect(screen.getByText("Customers")).toBeVisible();
    expect(screen.getByText("Sales User")).toBeVisible();
  });

  it("shows an empty state when the module provides nothing", async () => {
    stubBackend(detail({ provides_entities: [], provides_roles: [], provides_features: [] }), []);
    renderDetail();

    expect(await screen.findByText("Provides")).toBeVisible();
    expect(
      screen.getByText("This module does not provide entities, roles or features."),
    ).toBeVisible();
  });

  it("shows which features are off and which app would provide them", async () => {
    stubBackend(
      detail({
        unmet_uses: [{ feature: "post.send", fallback: "skip", providers: ["courier"] }],
      }),
      [],
    );
    renderDetail();

    expect(await screen.findByText("Works without")).toBeVisible();
    expect(screen.getByText(/post\.send/)).toBeVisible();
    expect(screen.getByText(/add courier for full functionality/)).toBeVisible();
  });

  it("says every optional feature is available when nothing is unmet", async () => {
    stubBackend(detail(), []);
    renderDetail();

    expect(await screen.findByText("Works without")).toBeVisible();
    expect(screen.getByText("Every optional feature this app uses is available.")).toBeVisible();
  });

  it("shows the operator note instead of Enable for not-installed modules", async () => {
    stubBackend(detail({ installed: false, enabled: false }), []);
    renderDetail();
    asAdmin();

    expect(await screen.findByRole("heading", { name: "CRM" })).toBeVisible();
    expect(screen.getByRole("note")).toHaveTextContent(
      "Installing and upgrading modules is done by your platform operator.",
    );
    expect(screen.queryByRole("button", { name: "Enable" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Disable" })).not.toBeInTheDocument();
  });

  it("tells non-admins that only tenant admins may change state", async () => {
    stubBackend(detail(), []);
    renderDetail();

    expect(await screen.findByRole("heading", { name: "CRM" })).toBeVisible();
    const notes = screen.getAllByRole("note");
    expect(notes).toHaveLength(2);
    expect(notes[0]).toHaveTextContent("Only administrators can enable or disable");
    expect(notes[1]).toHaveTextContent("platform operations");
    expect(screen.queryByRole("button", { name: "Enable" })).not.toBeInTheDocument();
  });

  it("previews and enables an app end to end with a toast", async () => {
    const posted: PostedCall[] = [];
    stubBackend(detail(), posted);
    const user = userEvent.setup();
    renderDetail();
    asAdmin();

    await user.click(await screen.findByRole("button", { name: "Enable" }));
    const dialog = await screen.findByRole("dialog", { name: "Enable CRM?" });
    expect(dialog).toBeVisible();
    // Preview: the module plus its disabled dependency.
    expect(await within(dialog).findByText("stock")).toBeVisible();
    expect(within(dialog).getByText(/Already enabled: base/)).toBeVisible();

    await user.click(within(dialog).getByRole("button", { name: "Enable" }));
    await waitFor(() => {
      expect(
        posted.some((call) => call.body !== null && !("preview" in (call.body as object))),
      ).toBe(true);
    });
    expect(successToasts()).toContain("crm enabled (2 modules).");
    await waitFor(() => {
      expect(screen.queryByRole("dialog", { name: "Enable CRM?" })).not.toBeInTheDocument();
    });
  });

  it("requires explicit acknowledgement for a disable cascade and forces", async () => {
    const posted: PostedCall[] = [];
    stubBackend(detail({ name: "stock", title: "Inventory", enabled: true }), posted);
    const user = userEvent.setup();
    renderDetail("stock");
    asAdmin();

    await user.click(await screen.findByRole("button", { name: "Disable" }));
    const disableDialog = await screen.findByRole("dialog", { name: "Disable Inventory?" });
    expect(await within(disableDialog).findByText("crm")).toBeVisible();

    const confirm = within(disableDialog).getByRole("button", { name: "Disable" });
    expect(confirm).toBeDisabled();
    await user.click(screen.getByLabelText(/I understand/));
    expect(confirm).toBeEnabled();
    await user.click(confirm);

    await waitFor(() => {
      expect(posted).toContainEqual({ url: "stock", body: { force: true } });
    });
    expect(successToasts()).toContain("stock disabled (2 modules).");
  });

  it("surfaces a forbidden preview with an explanation", async () => {
    const posted: PostedCall[] = [];
    stubBackend(detail({ name: "stock", title: "Inventory", enabled: true }), posted);
    server.use(
      http.post("/api/v1/modules/:name/disable", () =>
        HttpResponse.json(
          { title: "Only tenant admins may change module state." },
          { status: 403 },
        ),
      ),
    );
    const user = userEvent.setup();
    renderDetail("stock");
    asAdmin();

    await user.click(await screen.findByRole("button", { name: "Disable" }));
    const dialog = await screen.findByRole("dialog", { name: "Disable Inventory?" });
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "Only administrators can change module state.",
    );
    expect(within(dialog).getByRole("button", { name: "Disable" })).toBeDisabled();
  });

  it("explains a missing app with a way back", async () => {
    stubBackend(detail(), []);
    renderDetail("nope");

    expect(await screen.findByRole("alert")).toHaveTextContent('No app named "nope" was found.');
    expect(screen.getByRole("link", { name: "Back to Apps" })).toBeVisible();
  });

  it("offers Install to platform operators for not-installed modules", async () => {
    stubBackend(detail({ installed: false, enabled: false }), []);
    renderDetail();
    asPlatformAdmin();

    await userEvent.click(await screen.findByRole("button", { name: "Install" }));
    expect(await screen.findByRole("dialog", { name: "Install CRM?" })).toBeVisible();
    expect(screen.queryByRole("note")).not.toBeInTheDocument();
  });

  it("offers Upgrade and Uninstall to platform operators", async () => {
    stubBackend(detail({ enabled: true }), []);
    renderDetail();
    asPlatformAdmin();

    expect(await screen.findByRole("heading", { name: "CRM" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Upgrade" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Uninstall" })).toBeVisible();
    expect(screen.queryByRole("note")).not.toBeInTheDocument();
  });

  it("hides platform actions from tenant admins with the platform note", async () => {
    stubBackend(detail({ enabled: true }), []);
    renderDetail();
    asAdmin();

    expect(await screen.findByRole("heading", { name: "CRM" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "Upgrade" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Uninstall" })).not.toBeInTheDocument();
    expect(screen.getByRole("note")).toHaveTextContent("platform operations");
  });

  it("upgrades end to end through the job view with a result toast", async () => {
    stubBackend(detail({ enabled: true }), []);
    stubPlatform();
    const user = userEvent.setup();
    renderDetail();
    asPlatformAdmin();

    await user.click(await screen.findByRole("button", { name: "Upgrade" }));
    const dialog = await screen.findByRole("dialog", { name: "Upgrade CRM?" });
    expect(await within(dialog).findByText("stock")).toBeVisible();
    expect(within(dialog).getByText("Pending migrations: 2.")).toBeVisible();

    await user.click(within(dialog).getByRole("button", { name: "Upgrade" }));
    expect(await within(dialog).findByText("upgrade crm succeeded.")).toBeVisible();
    await waitFor(() => {
      expect(successToasts()).toContain("upgrade crm succeeded.");
    });
  });
});
