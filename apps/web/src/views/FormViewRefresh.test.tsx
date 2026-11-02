import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { useState, type JSX, type ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { frontendRegistry, I18nProvider, useSessionStore } from "@justerp/engine";
import { registerDefaultWidgets } from "@justerp/ui";
import { server } from "../test/msw/server.js";
import { fakeBackend } from "../test/msw/handlers.js";
import {
  customerFormView,
  customerListView,
  customerMeta,
  customerRecords,
} from "../test/fixtures.js";
import { testI18nMessages } from "../test/render.js";
import { FormView } from "./FormView.js";

// Views subscribe to realtime hints; stub the channel surface so view tests
// stay on the unit side (the hook itself is covered in engine/realtime.test).
vi.mock("../app/supabaseClient.js", () => {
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

function productionWrapper(queryClient: QueryClient) {
  registerDefaultWidgets(frontendRegistry);
  useSessionStore.getState().setSession({
    tenantId: "tenant-1",
    userId: "user-1",
    email: "test@example.com",
    accessToken: "test-token",
  });
  return function Wrapper({ children }: { children: ReactNode }): JSX.Element {
    return (
      <QueryClientProvider client={queryClient}>
        <I18nProvider initialLanguage="en" initialMessages={testI18nMessages()}>
          <MemoryRouter initialEntries={["/"]}>{children}</MemoryRouter>
        </I18nProvider>
      </QueryClientProvider>
    );
  };
}

function Toggle() {
  const [show, setShow] = useState(true);
  return (
    <>
      <button onClick={() => setShow((show) => !show)}>toggle</button>
      {show ? <FormView entity={ENTITY} documentId="rec-1" /> : <p>away</p>}
    </>
  );
}

function statusField(): HTMLElement {
  return screen.getByRole("combobox", { name: /Status/ });
}

function useStaleBackend(): void {
  server.use(
    ...fakeBackend(ENTITY, {
      meta: customerMeta,
      formView: customerFormView,
      listView: customerListView,
      records: customerRecords.map((record) =>
        record["id"] === "rec-1" ? { ...record, status: "Lead", version: 2 } : { ...record },
      ),
    }),
  );
}

/** The server moves the status without moving the version (raw SQL). */
function moveStatusServerSide(): void {
  server.use(
    http.get("/api/v1/resource/test.Customer/rec-1", () =>
      HttpResponse.json({
        id: "rec-1",
        name: "CUST-00001",
        customer_name: "Acme",
        status: "Active",
        version: 2,
      }),
    ),
  );
}

describe("<FormView> refresh on same-version server moves (issue 274)", () => {
  it("adopts the moved status when the form is clean", async () => {
    useStaleBackend();
    const user = userEvent.setup();
    // Production-like cache: a remount inside the 30s stale window reuses
    // the cached copy first, then the revisit refetch lands fresher data.
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: Infinity, staleTime: 30_000 } },
    });
    render(<Toggle />, { wrapper: productionWrapper(queryClient) });

    await screen.findByLabelText(/Customer name/);
    await waitFor(() => expect(statusField()).toHaveTextContent("Lead"));

    moveStatusServerSide();
    await user.click(screen.getByRole("button", { name: "toggle" }));
    await screen.findByText("away");
    await user.click(screen.getByRole("button", { name: "toggle" }));
    await screen.findByLabelText(/Customer name/);

    await waitFor(() => expect(statusField()).toHaveTextContent("Active"));
  });

  it("keeps the user's edits and raises the banner when the form is dirty", async () => {
    useStaleBackend();
    const user = userEvent.setup();
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: Infinity, staleTime: 30_000 } },
    });
    render(<FormView entity={ENTITY} documentId="rec-1" />, {
      wrapper: productionWrapper(queryClient),
    });

    const name = await screen.findByLabelText(/Customer name/);
    await waitFor(() => expect(statusField()).toHaveTextContent("Lead"));
    await user.type(name, " (edited)");
    await waitFor(() => expect(name).toHaveValue("Acme (edited)"));

    // The server moves under the mounted, dirty form (e.g. a realtime-hint
    // refetch): the user's edits win and the banner offers the reload path.
    moveStatusServerSide();
    await queryClient.invalidateQueries();

    await waitFor(() =>
      expect(
        screen.getByRole("alertdialog", { name: /changed by someone else/i }),
      ).toBeInTheDocument(),
    );
    expect(statusField()).toHaveTextContent("Lead");
    expect(name).toHaveValue("Acme (edited)");
  });
});
