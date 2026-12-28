/**
 * A module's texts load after the app has started (#614). Until they are in,
 * nobody sees or hears a technical name: the module's pages wait with the
 * loading state, what it adds to other pages appears with its texts, and the
 * wait has an end.
 */
import {
  frontendRegistry,
  I18nProvider,
  loadMessages,
  ModuleTexts,
  registerKernelCatalogs,
  registerModuleCatalogs,
  resetI18nWarnings,
  resetModuleCatalogs,
  Slot,
  TEXTS_WAIT_LIMIT_MS,
  useI18n,
  useSessionStore,
  type Catalog,
  type CatalogLoader,
} from "@justerp/engine";
import reportingModule from "@justerp/module-reporting";
import { QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import type { JSX } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AuthProvider } from "../app/auth.js";
import { AppRoutes } from "../App.js";
import { customerMeta } from "../test/fixtures.js";
import { FakeAuthSidecar } from "../test/msw/auth.js";
import { fakeBackend } from "../test/msw/handlers.js";
import { server } from "../test/msw/server.js";
import { testQueryClient } from "../test/render.js";

const reportingFiles = import.meta.glob(
  "../../../../modules/reporting/src/erp_reporting/i18n/*.json",
) as Record<string, CatalogLoader>;

const PROBE = {
  en: { "probe.title": "Probe page" },
  hu: { "probe.title": "Próbaoldal" },
} satisfies Record<string, Catalog>;

/** Catalog files that answer when the test says so. */
function lateFiles(files: Record<string, CatalogLoader>): {
  loaders: Record<string, CatalogLoader>;
  arrive: (...languages: string[]) => Promise<void>;
} {
  const gates = new Map<string, () => void>();
  const loaders: Record<string, CatalogLoader> = {};
  for (const [path, load] of Object.entries(files)) {
    const language = path.slice(path.lastIndexOf("/") + 1, -".json".length);
    const gate = new Promise<void>((resolve) => gates.set(language, resolve));
    loaders[path] = () => gate.then(load);
  }
  const arrive = async (...languages: string[]): Promise<void> => {
    for (const language of languages) gates.get(language)?.();
    // The files behind the gates are real imports.
    await act(async () => {
      for (const [path, loader] of Object.entries(loaders)) {
        if (languages.some((language) => path.endsWith(`/${language}.json`))) await loader();
      }
    });
  };
  return { loaders, arrive };
}

function lateProbe(): ReturnType<typeof lateFiles> {
  const late = lateFiles(
    Object.fromEntries(
      Object.entries(PROBE).map(([language, texts]) => [
        `./${language}.json`,
        () => Promise.resolve(texts),
      ]),
    ),
  );
  registerModuleCatalogs("probe", late.loaders);
  return late;
}

/** Every text and accessible name the page has had, however briefly. */
function watchTexts(): () => string {
  const seen: string[] = [];
  const read = (): void => {
    seen.push(document.body.textContent);
    for (const element of document.body.querySelectorAll("[aria-label],[title],[placeholder]")) {
      for (const name of ["aria-label", "title", "placeholder"]) {
        seen.push(element.getAttribute(name) ?? "");
      }
    }
  };
  const observer = new MutationObserver(read);
  observer.observe(document.body, {
    subtree: true,
    childList: true,
    characterData: true,
    attributes: true,
  });
  return () => {
    read();
    observer.disconnect();
    return seen.join("\n");
  };
}

/** The app's own providers: the usual test renderer waits for every text before it renders. */
function renderApp(route: string, language: string): void {
  useSessionStore.getState().setSession({
    tenantId: "tenant-1",
    userId: "user-1",
    email: "test@example.com",
    accessToken: "test-token",
  });
  render(
    <QueryClientProvider client={testQueryClient()}>
      <I18nProvider initialLanguage={language}>
        <MemoryRouter initialEntries={[route]}>
          <AuthProvider>
            <AppRoutes />
          </AuthProvider>
        </MemoryRouter>
      </I18nProvider>
    </QueryClientProvider>,
  );
}

function Probe(): JSX.Element {
  const { t, setLanguage } = useI18n();
  return (
    <>
      <h1>{t("probe.title")}</h1>
      <p>{t("auth.require.loading")}</p>
      <button type="button" onClick={() => setLanguage("hu")}>
        magyarul
      </button>
      <button type="button" onClick={() => setLanguage("en")}>
        in English
      </button>
    </>
  );
}

function renderProbe(language: string, gated = false): void {
  render(
    <I18nProvider initialLanguage={language}>
      {gated ? (
        <ModuleTexts module="probe" fallback={<p role="status">waiting</p>}>
          <Probe />
        </ModuleTexts>
      ) : (
        <Probe />
      )}
    </I18nProvider>,
  );
}

const heading = (): string => screen.getByRole("heading").textContent;

const passTime = (ms: number): Promise<void> =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });

beforeEach(() => {
  resetModuleCatalogs();
  resetI18nWarnings();
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("a module's page with late texts", () => {
  beforeEach(() => {
    frontendRegistry.registerModule(reportingModule);
    server.use(
      ...new FakeAuthSidecar({ signedIn: true }).handlers(),
      ...fakeBackend("test.Customer", { meta: customerMeta, records: [], navigation: [] }),
      http.get("/api/v1/resource/reporting.Dashboard", () => HttpResponse.json({ items: [] })),
    );
  });

  afterEach(() => {
    frontendRegistry.unregisterModule("reporting");
  });

  it("shows the loading state, never a technical name, until the texts are in", async () => {
    const late = lateFiles(reportingFiles);
    registerModuleCatalogs("reporting", late.loaders);
    const texts = watchTexts();

    renderApp("/reporting/dashboards", "hu");

    expect(await screen.findByText(/^(Loading page…|Oldal betöltése…)$/)).toHaveAttribute(
      "role",
      "status",
    );
    // The shell around the page does not wait for a module.
    expect(screen.getByRole("navigation", { name: /Primary|Fő/ })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Irányítópultok" })).not.toBeInTheDocument();

    await late.arrive("hu", "en");

    expect(await screen.findByRole("heading", { name: "Irányítópultok" })).toBeInTheDocument();
    expect(texts()).not.toMatch(/reporting\.[a-z_]+\.[a-z_]+/);
  });
});

describe("the kernel's texts while the English file does not come", () => {
  const kernelFiles = import.meta.glob(
    "../../../../packages/erp-core/src/erp_core/i18n/catalogs/*.json",
  ) as Record<string, CatalogLoader>;
  const KERNEL = {
    en: { "auth.require.loading": "Loading…" },
    hu: { "auth.require.loading": "Betöltés…" },
  } satisfies Record<string, Catalog>;

  afterEach(() => registerKernelCatalogs(kernelFiles));

  function lateKernel(): ReturnType<typeof lateFiles> {
    const late = lateFiles(
      Object.fromEntries(
        Object.entries(KERNEL).map(([language, texts]) => [
          `./${language}.json`,
          () => Promise.resolve(texts),
        ]),
      ),
    );
    registerKernelCatalogs(late.loaders);
    return late;
  }

  it("shows the Hungarian ones as soon as they are in", async () => {
    const late = lateKernel();
    renderProbe("hu");

    await late.arrive("hu");

    expect(screen.getByText("Betöltés…")).toBeInTheDocument();
  });

  it("shows texts that come after the limit", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    const kernel = lateKernel();
    const probe = lateProbe();
    renderProbe("hu", true);
    await passTime(TEXTS_WAIT_LIMIT_MS);
    expect(heading()).toBe("probe.title");

    await kernel.arrive("hu");
    expect(screen.getByText("Betöltés…")).toBeInTheDocument();

    // The module's Hungarian is shown when it comes, its English still on the way.
    await probe.arrive("hu");
    expect(heading()).toBe("Próbaoldal");
  });
});

describe("a suspended company met on a module's page", () => {
  beforeEach(() => {
    frontendRegistry.registerModule(reportingModule);
    server.use(
      ...new FakeAuthSidecar({ signedIn: true }).handlers(),
      http.get("/api/v1/me", () =>
        HttpResponse.json(
          { type: "tenant_suspended", title: "Company suspended", status: 403 },
          { status: 403 },
        ),
      ),
      http.get("/api/v1/session/tenants", () => HttpResponse.json([])),
    );
  });

  afterEach(() => {
    frontendRegistry.unregisterModule("reporting");
  });

  it("says so in the person's language without waiting for the module's texts", async () => {
    registerModuleCatalogs("reporting", lateFiles(reportingFiles).loaders);
    const texts = watchTexts();

    renderApp("/reporting/dashboards", "hu");

    expect(
      await screen.findByRole("heading", { name: "Ez a cég fel van függesztve" }),
    ).toBeInTheDocument();
    expect(texts()).not.toMatch(/(reporting|auth|shell)\.[a-z_]+\.[a-z_]+/);
  });
});

describe("the wait for a module's texts", () => {
  it("shows nothing for a late text, the key only for a missing one", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => undefined);
    const late = lateProbe();
    function Missing(): JSX.Element {
      return <output>{useI18n().t("probe.nowhere")}</output>;
    }
    render(
      <I18nProvider>
        <Probe />
        <Missing />
      </I18nProvider>,
    );

    expect(heading()).toBe("");
    expect(screen.getByRole("status")).toHaveTextContent("");
    expect(warn).not.toHaveBeenCalled();

    await late.arrive("en");

    expect(heading()).toBe("Probe page");
    expect(screen.getByRole("status")).toHaveTextContent("probe.nowhere");
  });

  it("ends after the limit, with the English that did arrive", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    const late = lateProbe();
    renderProbe("hu", true);
    await late.arrive("en");

    await passTime(TEXTS_WAIT_LIMIT_MS - 1);
    expect(screen.getByRole("status")).toHaveTextContent("waiting");

    await passTime(1);
    expect(heading()).toBe("Probe page");

    // The file is taken all the same when it does come.
    await late.arrive("hu");
    expect(heading()).toBe("Próbaoldal");
  });

  it("shows the key when no file has come by the limit, until the texts come", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    const late = lateProbe();
    renderProbe("en", true);

    // A control with no name at all can't be used, also not with a screen reader.
    await passTime(TEXTS_WAIT_LIMIT_MS);
    expect(heading()).toBe("probe.title");

    await late.arrive("en");
    expect(heading()).toBe("Probe page");
  });

  it("opens in English at once when the language's file cannot be loaded", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => undefined);
    registerModuleCatalogs("probe", {
      "./en.json": () => Promise.resolve(PROBE.en),
      "./hu.json": () => Promise.reject(new Error("offline")),
    });
    renderProbe("hu", true);

    expect(await screen.findByRole("heading", { name: "Probe page" })).toBeInTheDocument();
  });

  it("keeps the previous language until the new texts are all in", async () => {
    const late = lateProbe();
    renderProbe("en", true);
    await late.arrive("en");
    // The kernel file is a real import: it has to be on screen before the switch.
    await act(() => loadMessages("en", []));

    fireEvent.click(screen.getByRole("button", { name: "magyarul" }));
    await act(() => loadMessages("hu", []));

    expect(heading()).toBe("Probe page");
    expect(screen.getByText("Loading…")).toBeInTheDocument();

    await late.arrive("hu");

    expect(heading()).toBe("Próbaoldal");
    expect(screen.getByText("Betöltés…")).toBeInTheDocument();
  });

  it("does not wait for ever to switch the language", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    const late = lateProbe();
    renderProbe("en", true);
    await late.arrive("en");
    // The kernel file is a real import: it has to be on screen before the switch.
    await act(() => loadMessages("en", []));

    fireEvent.click(screen.getByRole("button", { name: "magyarul" }));
    await act(() => loadMessages("hu", []));
    await passTime(TEXTS_WAIT_LIMIT_MS);

    expect(screen.getByText("Betöltés…")).toBeInTheDocument();
    expect(heading()).toBe("Probe page");
  });

  it("ignores a language that was left before its texts came", async () => {
    const late = lateProbe();
    renderProbe("en");
    await late.arrive("en");
    await act(() => loadMessages("en", []));

    fireEvent.click(screen.getByRole("button", { name: "magyarul" }));
    fireEvent.click(screen.getByRole("button", { name: "in English" }));
    await act(() => loadMessages("en", []));
    await late.arrive("hu");
    await act(() => loadMessages("hu", []));

    expect(heading()).toBe("Probe page");
    expect(screen.getByText("Loading…")).toBeInTheDocument();
  });

  it("keeps the texts on screen for what a switch of language has not loaded", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    const never = (): Promise<Catalog> => new Promise(() => undefined);
    let asked = 0;
    registerModuleCatalogs("probe", {
      "./en.json": () => (++asked === 1 ? Promise.resolve(PROBE.en) : never()),
      "./hu.json": never,
    });
    renderProbe("en", true);
    await act(() => loadMessages("en", []));
    expect(heading()).toBe("Probe page");

    fireEvent.click(screen.getByRole("button", { name: "magyarul" }));
    await act(() => loadMessages("hu", []));
    await passTime(TEXTS_WAIT_LIMIT_MS);

    expect(screen.getByText("Betöltés…")).toBeInTheDocument();
    expect(heading()).toBe("Probe page");
  });

  it("covers a module registered after the app has started", async () => {
    render(
      <I18nProvider>
        <ModuleTexts module="probe" fallback={<p role="status">waiting</p>}>
          <Probe />
        </ModuleTexts>
      </I18nProvider>,
    );
    await act(() => loadMessages("en", []));

    let late: ReturnType<typeof lateFiles> | undefined;
    act(() => {
      late = lateProbe();
    });
    expect(screen.getByRole("status")).toHaveTextContent("waiting");

    await late?.arrive("en");
    expect(heading()).toBe("Probe page");
  });

  it("adds a module's part of another page only with its texts", async () => {
    const late = lateProbe();
    function Note(): JSX.Element {
      return <button type="button">{useI18n().t("probe.title")}</button>;
    }
    frontendRegistry.registerModule({ name: "probe", slots: { "app.header.actions": Note } });
    try {
      render(
        <I18nProvider>
          <Slot name="app.header.actions" />
        </I18nProvider>,
      );
      expect(screen.queryByRole("button")).not.toBeInTheDocument();

      await late.arrive("en");
      expect(screen.getByRole("button", { name: "Probe page" })).toBeInTheDocument();
    } finally {
      frontendRegistry.unregisterModule("probe");
    }
  });
});
