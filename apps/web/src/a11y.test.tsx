// @vitest-environment justerp-jsdom
import "@testing-library/jest-dom/vitest";
import { useUiStore } from "@justerp/engine";
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { axe } from "vitest-axe";
import "vitest-axe/extend-expect";
import { CommandPalette } from "./app/CommandPalette.js";
import { WidgetGallery } from "./gallery.js";
import {
  customerFormView,
  customerListView,
  customerMeta,
  customerRecords,
} from "./test/fixtures.js";
import { fakeBackend } from "./test/msw/handlers.js";
import { server } from "./test/msw/server.js";
import { renderWithProviders } from "./test/render.js";
import { FormView } from "./views/FormView.js";
import { ListView } from "./views/ListView.js";

/** Fail on any axe violation; `violations` carries the rule-by-rule detail. */
async function expectNoViolations(target: Element): Promise<void> {
  const results = await axe(target);
  expect(results.violations).toEqual([]);
}

// Views subscribe to realtime hints; stub the channel surface so view tests
// stay on the unit side (the hook itself is covered in engine/realtime.test).
vi.mock("./app/supabaseClient.js", () => {
  function stubChannel() {
    const channel = {
      on: () => channel,
      subscribe: () => channel,
      unsubscribe: () => undefined,
    };
    return channel;
  }
  return { getSupabase: () => ({ channel: () => stubChannel() }) };
});

const ENTITY = "test.Customer";

function useBackend() {
  server.use(
    ...fakeBackend(ENTITY, {
      meta: customerMeta,
      formView: customerFormView,
      listView: customerListView,
      records: customerRecords,
    }),
  );
}

// jsdom ships an empty document shell; give axe the document metadata real
// pages carry so document-level rules judge our markup, not the harness.
document.title = "JustERP";
document.documentElement.setAttribute("lang", "en");

describe("accessibility", () => {
  it("list view has no violations once records load", async () => {
    useBackend();
    const { container } = renderWithProviders(
      <main>
        <ListView entity={ENTITY} />
      </main>,
    );
    await screen.findByText("Acme");
    await expectNoViolations(container);
  });

  it("form view has no violations once the document loads", async () => {
    useBackend();
    const { container } = renderWithProviders(
      <main>
        <FormView entity={ENTITY} documentId="rec-1" />
      </main>,
    );
    await screen.findByLabelText(/Status/);
    await expectNoViolations(container);
  });

  it("widget gallery has no violations", async () => {
    const { container } = renderWithProviders(<WidgetGallery />);
    expect(screen.getByLabelText("Status")).toBeInTheDocument();
    await expectNoViolations(container);
  });

  it("open command palette has no violations", async () => {
    useBackend();
    useUiStore.getState().setCommandPaletteOpen(true);
    renderWithProviders(<CommandPalette />);
    expect(await screen.findByRole("dialog", { name: "Command palette" })).toBeInTheDocument();
    const user = userEvent.setup();
    // Focus the search input so the listbox renders before the audit runs.
    await user.click(screen.getByRole("combobox"));
    expect(await screen.findByRole("listbox")).toBeInTheDocument();
    await expectNoViolations(document.body);
  });
});
