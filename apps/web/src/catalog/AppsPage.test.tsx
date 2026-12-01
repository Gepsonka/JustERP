import type { ModuleSummary } from "@justerp/engine";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import { server } from "../test/msw/server.js";
import { renderWithProviders } from "../test/render.js";
import { AppsPage } from "./AppsPage.js";

const CATALOG: ModuleSummary[] = [
  {
    name: "crm",
    title: "CRM",
    application: true,
    category: "Sales",
    summary: "Track leads and opportunities",
    icon: "Users",
    installed: true,
    enabled: true,
    dependents: [],
    unmet_uses: [],
  },
  {
    name: "stock",
    title: "Inventory",
    application: true,
    category: "Inventory",
    summary: "Warehouses and stock moves",
    icon: "Boxes",
    installed: true,
    enabled: false,
    dependents: [],
    unmet_uses: [],
  },
  {
    name: "base_bridge",
    title: "Base bridge",
    application: false,
    category: null,
    summary: "Technical plumbing",
    icon: null,
    installed: true,
    enabled: false,
    dependents: [],
    unmet_uses: [],
  },
];

function stubCatalog(modules: ModuleSummary[] = CATALOG): void {
  server.use(http.get("/api/v1/modules", () => HttpResponse.json(modules)));
}

describe("AppsPage", () => {
  it("lists applications by default with their state badges", async () => {
    stubCatalog();
    renderWithProviders(<AppsPage />);

    expect(await screen.findByRole("heading", { name: "Apps" })).toBeVisible();
    // Apps only by default: the technical bridge stays hidden.
    expect(await screen.findByRole("link", { name: /CRM — Enabled/ })).toBeVisible();
    expect(screen.getByRole("link", { name: /Inventory — Disabled/ })).toBeVisible();
    expect(screen.queryByRole("link", { name: /Base bridge/ })).not.toBeInTheDocument();
    expect(screen.getByText("2 apps (apps only).")).toBeVisible();
  });

  it("searches across name, title and summary", async () => {
    stubCatalog();
    const user = userEvent.setup();
    renderWithProviders(<AppsPage />);
    await screen.findByRole("link", { name: /CRM/ });

    await user.type(screen.getByRole("searchbox", { name: "Search apps" }), "warehouse");
    await waitFor(() => {
      expect(screen.queryByRole("link", { name: /CRM/ })).not.toBeInTheDocument();
    });
    expect(screen.getByRole("link", { name: /Inventory/ })).toBeVisible();

    await user.clear(screen.getByRole("searchbox", { name: "Search apps" }));
    await user.type(screen.getByRole("searchbox", { name: "Search apps" }), "base_bridge");
    expect(await screen.findByText("No apps match the current search.")).toBeVisible();
  });

  it("toggles between apps-only and all modules", async () => {
    stubCatalog();
    const user = userEvent.setup();
    renderWithProviders(<AppsPage />);
    await screen.findByRole("link", { name: /CRM/ });

    await user.click(screen.getByRole("switch", { name: "Apps only" }));
    expect(await screen.findByRole("link", { name: /Base bridge — Disabled/ })).toBeVisible();
    expect(screen.getByText("3 apps.")).toBeVisible();
  });

  it("filters by category, including uncategorized modules", async () => {
    stubCatalog();
    const user = userEvent.setup();
    renderWithProviders(<AppsPage />);
    await screen.findByRole("link", { name: /CRM/ });

    // Radix Select: open the listbox, then pick the option.
    await user.click(screen.getByRole("combobox", { name: "Category" }));
    await user.click(await screen.findByRole("option", { name: "Sales" }));
    await waitFor(() => {
      expect(screen.queryByRole("link", { name: /Inventory/ })).not.toBeInTheDocument();
    });
    expect(screen.getByRole("link", { name: /CRM/ })).toBeVisible();

    await user.click(screen.getByRole("combobox", { name: "Category" }));
    await user.click(await screen.findByRole("option", { name: "Uncategorized" }));
    // Uncategorized module is technical: visible only with apps-only off.
    expect(await screen.findByText("No apps match the current search.")).toBeVisible();
    await user.click(screen.getByRole("switch", { name: "Apps only" }));
    expect(await screen.findByRole("link", { name: /Base bridge/ })).toBeVisible();
  });

  it("shows each card's summary and links to its detail page", async () => {
    stubCatalog();
    renderWithProviders(<AppsPage />);
    const card = await screen.findByRole("link", { name: /CRM — Enabled/ });
    expect(card).toHaveAttribute("href", "/apps/crm");
    expect(within(card).getByText("Track leads and opportunities")).toBeVisible();
  });

  it("explains an empty catalog and load failures with a retry", async () => {
    stubCatalog([]);
    renderWithProviders(<AppsPage />);
    expect(await screen.findByText("No apps are available in this workspace yet.")).toBeVisible();
  });

  it("retries after a load failure", async () => {
    const user = userEvent.setup();
    server.use(
      http.get("/api/v1/modules", () => HttpResponse.json({ title: "Boom" }, { status: 500 })),
    );
    renderWithProviders(<AppsPage />);
    expect(await screen.findByRole("alert")).toBeVisible();

    stubCatalog();
    await user.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByRole("link", { name: /CRM/ })).toBeVisible();
  });
});
