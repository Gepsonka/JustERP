import { useUiStore } from "@justerp/engine";
import { useIsFetching } from "@tanstack/react-query";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { useEffect } from "react";
import { Route, Routes, useLocation } from "react-router-dom";
import { describe, expect, it } from "vitest";
import { settingsFormView, settingsMeta, settingsRecord } from "../test/fixtures.js";
import { fakeBackend } from "../test/msw/handlers.js";
import { server } from "../test/msw/server.js";
import { renderWithProviders } from "../test/render.js";
import { FormPage, ListPage, SettingsPage } from "./pages.js";

const ENTITY = "test.Settings";
const SETTINGS_PATH = `/app/settings/${ENTITY}`;

function useSettingsBackend(
  overrides: {
    conflictOnce?: boolean;
    navigation?: { section: string; label: string; path: string; singleton?: boolean }[];
  } = {},
) {
  server.use(
    ...fakeBackend(ENTITY, {
      meta: settingsMeta,
      formView: settingsFormView,
      settings: { record: { ...settingsRecord }, conflictOnce: overrides.conflictOnce },
      navigation: overrides.navigation ?? [
        { section: "Test", label: "Settings", path: SETTINGS_PATH, singleton: true },
      ],
    }),
  );
}

/** In-flight query count: lets a negative assertion wait for the form to settle. */
function FetchingProbe() {
  const fetching = useIsFetching();
  return <span data-testid="fetching-queries">{fetching}</span>;
}

function ToastProbe() {
  const toasts = useUiStore((state) => state.toasts);
  return (
    <>
      {toasts.map((toast) => (
        <p key={toast.id}>{toast.title}</p>
      ))}
    </>
  );
}

/** Records every pathname the memory router visits (assert redirects). */
function LocationSpy({ seen }: { seen: string[] }) {
  const location = useLocation();
  useEffect(() => {
    seen.push(location.pathname);
  }, [location.pathname, seen]);
  return null;
}

function renderRoutes(route: string, seen: string[]) {
  return renderWithProviders(
    <>
      <LocationSpy seen={seen} />
      <Routes>
        <Route path="/app/:entity" element={<ListPage />} />
        <Route path="/app/:entity/new" element={<FormPage />} />
        <Route path="/app/settings/:entity" element={<SettingsPage />} />
      </Routes>
      <FetchingProbe />
      <ToastProbe />
    </>,
    { route },
  );
}

describe("<SettingsPage>", () => {
  it("loads the settings document and saves it with its version", async () => {
    useSettingsBackend();
    const user = userEvent.setup();
    renderRoutes(SETTINGS_PATH, []);

    // The page is titled by the entity label; there is no list around it.
    expect(await screen.findByRole("heading", { name: "Settings" })).toBeInTheDocument();
    expect(await screen.findByDisplayValue("ops@example.com")).toBeInTheDocument();

    await user.clear(screen.getByLabelText(/Sender/));
    await user.type(screen.getByLabelText(/Sender/), "billing@example.com");
    await user.click(screen.getByRole("button", { name: "Save" }));

    // Same toast contract as the normal form (the app shell renders it
    // with role="status"); the probe reads the same store here.
    expect(await screen.findByText("Saved")).toBeInTheDocument();

    // The next read sees the saved value (lazy document persists per tenant).
    expect(await screen.findByDisplayValue("billing@example.com")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "New" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /delete/i })).not.toBeInTheDocument();
  });

  it("reads what hangs below the settings again after saving them", async () => {
    useSettingsBackend();
    const seen: string[] = [];
    const record = ({ request }: { request: Request }) => {
      if (request.url.includes("/api/v1/settings/")) seen.push(request.method);
    };
    server.events.on("request:start", record);
    const user = userEvent.setup();
    renderRoutes(SETTINGS_PATH, []);

    await user.type(await screen.findByLabelText(/Sender/), "x");
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(seen).toEqual(["GET", "PATCH", "GET"]));
    server.events.removeListener("request:start", record);
  });

  it("shows the conflict banner when the version moved", async () => {
    useSettingsBackend({ conflictOnce: true });
    const user = userEvent.setup();
    renderRoutes(SETTINGS_PATH, []);

    await user.clear(await screen.findByLabelText(/Sender/));
    await user.type(screen.getByLabelText(/Sender/), "late@example.com");
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByRole("alertdialog")).toBeInTheDocument();
  });

  it("never probes the share right in settings mode", async () => {
    // Settings forms have no shareable row (FormView passes no document id
    // to the record-actions menu), so mounting one must not touch the
    // shares endpoint. The MSW default answers 403, which the probe treats
    // as "no right" — indistinguishable from no probe — so override it
    // with a recorder that keeps the same answer.
    const probed: string[] = [];
    server.use(
      http.get("/api/v1/shares", ({ request }) => {
        probed.push(new URL(request.url).pathname);
        return HttpResponse.json({ title: "share not allowed" }, { status: 403 });
      }),
    );
    useSettingsBackend();
    renderRoutes(SETTINGS_PATH, []);

    // The form loads (a mount-fired probe would have gone out long before
    // the document below resolves), then wait until no query is in flight:
    // any delayed probe would still be counted and recorded by then.
    expect(await screen.findByDisplayValue("ops@example.com")).toBeInTheDocument();
    await waitFor(() => expect(screen.getByTestId("fetching-queries")).toHaveTextContent("0"));
    expect(probed).toEqual([]);
  });

  it("redirects the list route of a singleton to its settings form", async () => {
    useSettingsBackend();
    const seen: string[] = [];
    renderRoutes(`/app/${ENTITY}`, seen);

    // List route resolves through the singleton gate to the settings path.
    expect(await screen.findByRole("heading", { name: "Settings" })).toBeInTheDocument();
    expect(seen[seen.length - 1]).toBe(SETTINGS_PATH);
  });

  it("redirects the new-record route of a singleton to its settings form", async () => {
    useSettingsBackend();
    const seen: string[] = [];
    renderRoutes(`/app/${ENTITY}/new`, seen);

    expect(await screen.findByRole("heading", { name: "Settings" })).toBeInTheDocument();
    expect(seen[seen.length - 1]).toBe(SETTINGS_PATH);
  });

  it("keeps the record routes of a regular entity untouched", async () => {
    server.use(
      ...fakeBackend("test.Ticket", {
        meta: {
          ...settingsMeta,
          key: "test.Ticket",
          label: "Ticket",
          singleton: false,
        },
        formView: settingsFormView,
        records: [{ ...settingsRecord, id: "rec-9" }],
        navigation: [{ section: "Test", label: "Ticket", path: "/app/test.Ticket" }],
      }),
    );
    const ticketSeen: string[] = [];
    renderWithProviders(
      <>
        <LocationSpy seen={ticketSeen} />
        <Routes>
          <Route path="/app/:entity" element={<ListPage />} />
        </Routes>
      </>,
      { route: "/app/test.Ticket" },
    );

    // A regular entity still renders its list (rows, New action).
    expect(await screen.findByRole("button", { name: "New" })).toBeInTheDocument();
    expect(ticketSeen[ticketSeen.length - 1]).toBe("/app/test.Ticket");
  });
});

describe("settings sidebar grouping", () => {
  it("splits singleton entries out of the app sections", async () => {
    useSettingsBackend({
      navigation: [
        { section: "Test", label: "Ticket", path: "/app/test.Ticket" },
        { section: "Test", label: "Settings", path: SETTINGS_PATH, singleton: true },
      ],
    });
    const { splitNavigation } = await import("../engine/navigation.js");
    const { sections, settingsSections } = splitNavigation([
      { section: "Test", label: "Ticket", path: "/app/test.Ticket" },
      { section: "Test", label: "Settings", path: SETTINGS_PATH, singleton: true },
    ]);
    // The ticket stays under Apps; the singleton moves to the Settings area.
    expect(sections).toHaveLength(1);
    expect(sections[0]?.items.map((item) => item.path)).toEqual(["/app/test.Ticket"]);
    expect(settingsSections).toHaveLength(1);
    expect(settingsSections[0]?.name).toBe("Test");
    expect(settingsSections[0]?.items.map((item) => item.path)).toEqual([SETTINGS_PATH]);
  });
});
