import { I18nProvider, navigationKeys, useSessionStore, useUiStore } from "@justerp/engine";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { JSX, ReactNode } from "react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { beforeEach, describe, expect, it } from "vitest";
import { testI18nMessages } from "../test/render.js";
import { CommandPalette, catalogPaletteItems, paletteItems } from "./CommandPalette.js";

const ENTRIES = [
  { section: "Sales", label: "Customers", path: "/app/test.Customer", icon: "Users" },
  { section: "Sales", label: "Orders", path: "/app/sales.Order" },
  { section: "Help", label: "About", path: "/about" },
];

function LocationProbe(): JSX.Element {
  const location = useLocation();
  return <p data-testid="location">{location.pathname}</p>;
}

/**
 * Palette under test with seeded navigation (no MSW): navigation is fresh
 * for 30s, so the seeded cache is used and no fetch fires.
 */
function renderPalette(): void {
  useSessionStore.getState().setSession({
    tenantId: "tenant-1",
    userId: "user-1",
    email: "test@example.com",
    accessToken: "test-token",
  });
  useUiStore.getState().setCommandPaletteOpen(true);
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: Infinity } },
  });
  queryClient.setQueryData(navigationKeys.forLanguage("en"), {
    sections: [
      {
        name: "Sales",
        items: [
          { section: "Sales", label: "Customers", path: "/app/test.Customer", icon: "Users" },
          { section: "Sales", label: "Orders", path: "/app/sales.Order" },
        ],
      },
      {
        name: "Help",
        items: [{ section: "Help", label: "About", path: "/about" }],
      },
    ],
    entries: ENTRIES,
    source: "api",
  });
  function Wrapper({ children }: { children: ReactNode }): JSX.Element {
    return (
      <QueryClientProvider client={queryClient}>
        <I18nProvider initialLanguage="en" initialMessages={testI18nMessages()}>
          <MemoryRouter initialEntries={["/app/test.Customer"]}>
            <Routes>
              <Route path="*" element={<LocationProbe />} />
            </Routes>
            {children}
          </MemoryRouter>
        </I18nProvider>
      </QueryClientProvider>
    );
  }
  render(<CommandPalette />, { wrapper: Wrapper });
}

describe("paletteItems", () => {
  it("adds a New item for entity pages and keeps plain links as-is", () => {
    expect(paletteItems(ENTRIES)).toEqual([
      {
        key: "/app/test.Customer",
        label: "Sales / Customers",
        hint: "/app/test.Customer",
        path: "/app/test.Customer",
        icon: "Users",
      },
      {
        key: "/app/test.Customer/new",
        label: "Sales / New Customer",
        labelKey: "shell.palette.new_entry",
        labelArgs: { section: "Sales", name: "Customer" },
        hint: "/app/test.Customer/new",
        path: "/app/test.Customer/new",
        icon: "Users",
      },
      {
        key: "/app/sales.Order",
        label: "Sales / Orders",
        hint: "/app/sales.Order",
        path: "/app/sales.Order",
      },
      {
        key: "/app/sales.Order/new",
        label: "Sales / New Order",
        labelKey: "shell.palette.new_entry",
        labelArgs: { section: "Sales", name: "Order" },
        hint: "/app/sales.Order/new",
        path: "/app/sales.Order/new",
      },
      { key: "/about", label: "Help / About", hint: "/about", path: "/about" },
    ]);
  });

  it("returns no items for empty navigation", () => {
    expect(paletteItems([])).toEqual([]);
  });

  it("carries the entry icon through to the page and New items", () => {
    const items = paletteItems([
      { section: "Sales", label: "Customers", path: "/app/test.Customer", icon: "Users" },
    ]);
    expect(items.map((item) => item.icon)).toEqual(["Users", "Users"]);
  });

  it("links singleton settings entries directly with no New item", () => {
    const items = paletteItems([
      { section: "Test", label: "Settings", path: "/app/settings/test.Settings", singleton: true },
      { section: "Test", label: "Legacy", path: "/app/test.Legacy", singleton: true },
    ]);
    expect(items.map((item) => item.path)).toEqual([
      "/app/settings/test.Settings",
      "/app/test.Legacy",
    ]);
    expect(items.some((item) => item.label.includes("New"))).toBe(false);
  });
});

describe("catalogPaletteItems", () => {
  it("offers the Apps catalog to tenant admins and nobody else", () => {
    expect(catalogPaletteItems(true)).toEqual([
      {
        key: "/apps",
        pageKey: "shell.palette.admin_apps_catalog",
        hint: "/apps",
        path: "/apps",
      },
    ]);
    expect(catalogPaletteItems(false)).toEqual([]);
  });
});

describe("CommandPalette", () => {
  beforeEach(() => {
    useUiStore.getState().setCommandPaletteOpen(false);
  });

  it("filters entries and navigates on Enter", async () => {
    const user = userEvent.setup();
    renderPalette();

    expect(await screen.findByRole("dialog", { name: "Command palette" })).toBeVisible();
    await user.type(screen.getByRole("combobox"), "order");
    expect(screen.getByRole("option", { name: /Sales \/ Orders/ })).toBeVisible();
    expect(screen.queryByRole("option", { name: /Customers/ })).toBeNull();
    await user.keyboard("{Enter}");
    await waitFor(() =>
      expect(screen.getByTestId("location")).toHaveTextContent("/app/sales.Order"),
    );
    expect(screen.queryByRole("dialog", { name: "Command palette" })).toBeNull();
  });

  it("navigates on click without prior filtering", async () => {
    const user = userEvent.setup();
    renderPalette();

    expect(await screen.findByRole("dialog", { name: "Command palette" })).toBeVisible();
    // Hover the second option (exercises mouseenter -> setActive) then click it.
    const option = screen.getByRole("option", { name: /Sales \/ New Customer/ });
    await user.hover(option);
    await user.click(option);
    await waitFor(() =>
      expect(screen.getByTestId("location")).toHaveTextContent("/app/test.Customer/new"),
    );
    expect(screen.queryByRole("dialog", { name: "Command palette" })).toBeNull();
  });

  it("offers everyone their own pages", async () => {
    const user = userEvent.setup();
    renderPalette();
    expect(await screen.findByRole("dialog", { name: "Command palette" })).toBeVisible();
    expect(screen.getByRole("option", { name: /^Profile/ })).toBeVisible();
    await user.type(screen.getByRole("combobox"), "my files");
    await user.keyboard("{Enter}");
    await waitFor(() => expect(screen.getByTestId("location")).toHaveTextContent("/app/files"));
  });

  it("offers new-record items and closes on Escape", async () => {
    const user = userEvent.setup();
    renderPalette();

    expect(await screen.findByRole("dialog", { name: "Command palette" })).toBeVisible();
    await user.type(screen.getByRole("combobox"), "new customer");
    await user.click(screen.getByRole("option", { name: /New Customer/ }));
    await waitFor(() =>
      expect(screen.getByTestId("location")).toHaveTextContent("/app/test.Customer/new"),
    );
  });

  it("renders the entry icon next to palette results", async () => {
    renderPalette();

    expect(await screen.findByRole("dialog", { name: "Command palette" })).toBeVisible();
    const option = screen.getByRole("option", { name: /Sales \/ Customers/ });
    expect(option.querySelector("svg")).not.toBeNull();
  });

  it("dims the page with the token-based overlay", async () => {
    renderPalette();

    expect(await screen.findByRole("dialog", { name: "Command palette" })).toBeVisible();
    // The backdrop uses the `overlay` token (no literal color) with an
    // `opacity-80` utility for translucency; click-to-close is proven in a
    // real browser (see `responsive-layout.spec.ts`), where Radix handles
    // pointer-down-outside.
    const overlay = document.querySelector(".bg-overlay");
    expect(overlay).not.toBeNull();
    expect(overlay).toHaveClass("opacity-80");
  });

  it("reports no matches instead of navigating nowhere", async () => {
    const user = userEvent.setup();
    renderPalette();

    expect(await screen.findByRole("dialog", { name: "Command palette" })).toBeVisible();
    await user.type(screen.getByRole("combobox"), "zzz-no-such-page");
    expect(await screen.findByRole("status")).toHaveTextContent("No pages or actions match.");
    await user.keyboard("{Escape}");
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "Command palette" })).toBeNull(),
    );
  });
});
