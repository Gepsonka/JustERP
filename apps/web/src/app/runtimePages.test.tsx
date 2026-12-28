/**
 * The pages of modules installed at run time (issues #624 and #637): a path they own is not "not
 * found" while their code is on its way, nor when it cannot be had. Only the import of the verified
 * bytes is stood in for: the list, the fetch and the integrity check are the real ones.
 */
import {
  defineFrontendModule,
  frontendModulesKeys,
  frontendRegistry,
  navigationKeys,
  sha384Sri,
  useI18n,
  useSessionStore,
  type FrontendModule,
} from "@justerp/engine";
import { toast } from "@justerp/ui";
import type { QueryClient } from "@tanstack/react-query";
import { act, screen, waitFor } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { useEffect, useState, type JSX } from "react";
import { useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AppRoutes } from "../App.js";
import { crashedModules } from "../engine/crashedModules.js";
import { FakeAuthSidecar } from "../test/msw/auth.js";
import { server } from "../test/msw/server.js";
import { renderWithProviders, testQueryClient } from "../test/render.js";
import { AuthProvider } from "./auth.js";
import { PAGE_WAIT_LIMIT_MS } from "./UnknownPage.js";

const imported: string[] = [];
let listed = 0;
/** What an import waits for, where a test holds one up. */
let importing: Promise<void> = Promise.resolve();
const bundles = new Map<string, FrontendModule>();

vi.mock("@justerp/engine", async (importOriginal) => {
  const mod = await importOriginal<typeof import("@justerp/engine")>();
  const load: typeof mod.loadRuntimeModules = (infos, bundled, signing, deps) =>
    mod.loadRuntimeModules(infos, bundled, signing, {
      ...deps,
      importBundle: (info) => {
        imported.push(info.module);
        return importing.then(() => ({ default: bundles.get(info.module) }));
      },
    });
  return { ...mod, loadRuntimeModules: load };
});

const reportError = vi.hoisted(() => vi.fn());
vi.mock("./reportError.js", () => ({ reportError }));

const BYTES = new TextEncoder().encode("export default {}");

function XrtPage(): JSX.Element {
  // Typed text of the page's own: lost if the module were registered a second time.
  const [typed, setTyped] = useState("");
  return (
    <>
      <h1>XRT board</h1>
      <input aria-label="Note" value={typed} onChange={(event) => setTyped(event.target.value)} />
    </>
  );
}

function Exploding(): never {
  throw new Error("page blew up");
}

function xrt(component: () => JSX.Element = XrtPage, paths = ["/xrt"]): FrontendModule {
  return defineFrontendModule({
    name: "xrt",
    routes: paths.map((path) => ({ path, component })),
  });
}

let switchLanguage: (language: string) => void = () => undefined;

function Where(): JSX.Element {
  const { setLanguage } = useI18n();
  useEffect(() => {
    switchLanguage = setLanguage;
  }, [setLanguage]);
  return <output aria-label="Address">{useLocation().pathname}</output>;
}

/** The bundle is held back until the returned function is called. */
function runtimeBackend({
  pages = ["/xrt"],
  integrity,
  list = 200,
  entry: overrides = {},
  signing = { required: false, key_id: null, public_key: null },
  roles = [],
}: {
  pages?: string[];
  integrity?: string;
  list?: number;
  /** Fields of the module's entry in the list, over the usual ones. */
  entry?: Record<string, unknown>;
  signing?: unknown;
  roles?: string[];
} = {}): () => void {
  let release = (): void => undefined;
  const released = new Promise<void>((resolve) => {
    release = resolve;
  });
  server.use(
    ...new FakeAuthSidecar({ signedIn: true }).handlers(),
    http.get("/api/v1/me", () =>
      HttpResponse.json({ user_id: "user-1", tenant_id: "tenant-1", roles }),
    ),
    http.get("/api/v1/modules", () => HttpResponse.json([])),
    http.get("/api/v1/meta/navigation", () => HttpResponse.json({ navigation: [] })),
    http.get("/api/v1/meta/features", () => HttpResponse.json({ features: [] })),
    http.get("/api/v1/session/tenants", () => HttpResponse.json([])),
    http.get("/api/v1/meta/theme/mode", () => HttpResponse.json({ mode: "system" })),
    http.get("/api/v1/meta/theme", () => new HttpResponse(null, { status: 404 })),
    http.get("/api/v1/meta/branding", () => HttpResponse.json({ logo: null, favicon: null })),
    http.get("/api/v1/meta/frontend-modules", async () => {
      listed += 1;
      if (list !== 200) return new HttpResponse(null, { status: list });
      return HttpResponse.json({
        modules: [
          {
            module: "xrt",
            version: "0.1.0",
            entry: "/api/v1/frontend-modules/xrt/0.1.0/index.js",
            integrity: integrity ?? (await sha384Sri(BYTES)),
            pages,
            ...overrides,
          },
        ],
        signing,
      });
    }),
    http.get("/api/v1/frontend-modules/xrt/0.1.0/index.js", async () => {
      await released;
      return HttpResponse.arrayBuffer(BYTES.slice().buffer);
    }),
  );
  return release;
}

function open(
  route: string,
  queryClient: QueryClient = testQueryClient(),
  language = "en",
): QueryClient {
  renderWithProviders(
    <AuthProvider>
      <AppRoutes />
      <Where />
    </AuthProvider>,
    { route, queryClient, language },
  );
  return queryClient;
}

beforeEach(() => {
  imported.length = 0;
  listed = 0;
  importing = Promise.resolve();
  reportError.mockClear();
  // Toasts outlive the screen that showed them.
  toast.dismiss();
  bundles.set("xrt", xrt());
});

afterEach(() => {
  frontendRegistry.unregisterModule("xrt");
  frontendRegistry.setEnabledModules(null);
  crashedModules.clear();
});

describe("a page of a run-time module", () => {
  it("is loading, not missing, until the module's code is in", async () => {
    const release = runtimeBackend();
    open("/xrt");

    expect(await screen.findByText("Loading page…")).toBeVisible();
    expect(screen.queryByText("Page not found.")).not.toBeInTheDocument();
    release();
    expect(await screen.findByRole("heading", { name: "XRT board" })).toBeVisible();
  });

  it("is waited for under /app too, where lists and records live", async () => {
    bundles.set("xrt", xrt(XrtPage, ["/app/xrt/board", "/app/xrtsheet"]));
    for (const path of ["/app/xrt/board", "/app/xrtsheet"]) {
      const release = runtimeBackend({ pages: ["/app/xrt"] });
      open(path);
      expect(await screen.findByText("Loading page…")).toBeVisible();
      release();
      expect(await screen.findByRole("heading", { name: "XRT board" })).toBeVisible();
      document.body.innerHTML = "";
      frontendRegistry.unregisterModule("xrt");
    }
  });

  it("says that the module could not be loaded, on its pages only", async () => {
    runtimeBackend({ integrity: await sha384Sri(new Uint8Array([1])) })();
    open("/xrt/42");

    expect(await screen.findByText("This module failed to load.")).toBeVisible();
    expect(screen.getByText(/Module xrt was disabled/)).toBeVisible();
    expect(screen.queryByText("Page not found.")).not.toBeInTheDocument();
  });

  it("is not claimed by a failed module for another path", async () => {
    runtimeBackend({ integrity: await sha384Sri(new Uint8Array([1])) })();
    open("/xrtra");

    expect(await screen.findByText("Page not found.")).toBeVisible();
    expect(screen.queryByText("This module failed to load.")).not.toBeInTheDocument();
  });

  it("says that it could not be loaded when the list of modules cannot be had", async () => {
    runtimeBackend({ list: 500 });
    open("/xrt");

    expect(await screen.findByText("This page could not be loaded.")).toBeVisible();
    expect(screen.queryByText("Page not found.")).not.toBeInTheDocument();
  });

  it("says that the module failed after its page crashed, and leaves it off", async () => {
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    bundles.set("xrt", xrt(Exploding));
    runtimeBackend({ pages: [] })();
    const client = open("/xrt");

    expect(await screen.findByText("This module failed to load.")).toBeVisible();
    expect(screen.queryByText("Page not found.")).not.toBeInTheDocument();
    await act(() => client.invalidateQueries({ queryKey: frontendModulesKeys.all }));
    expect(imported).toEqual(["xrt"]);
    expect(screen.getByText("This module failed to load.")).toBeVisible();
    vi.mocked(console.error).mockRestore();
  });

  it("keeps what is loaded when the list is fetched again", async () => {
    runtimeBackend()();
    const client = open("/xrt");
    const note = await screen.findByLabelText("Note");
    const { default: userEvent } = await import("@testing-library/user-event");
    await userEvent.type(note, "half a sentence");

    await act(() => client.invalidateQueries({ queryKey: frontendModulesKeys.all }));
    expect(imported).toEqual(["xrt"]);
    expect(screen.getByLabelText("Note")).toHaveValue("half a sentence");
    expect(reportError).not.toHaveBeenCalled();
  });

  it("is loaded once when the list is fetched again during the first load", async () => {
    let release = (): void => undefined;
    importing = new Promise((resolve) => {
      release = resolve;
    });
    runtimeBackend()();
    const client = open("/xrt");
    // The bundle is past the fetch, which a cancelled round would have stopped.
    await waitFor(() => expect(imported).toEqual(["xrt"]));

    await act(async () => {
      await client.cancelQueries({ queryKey: frontendModulesKeys.all });
      void client.invalidateQueries({ queryKey: frontendModulesKeys.all });
      // Time enough for a second round to import the bundle as well, were it not waiting.
      await waitFor(() => expect(listed).toBe(2));
      await new Promise((resolve) => setTimeout(resolve, 200));
    });
    release();
    expect(await screen.findByRole("heading", { name: "XRT board" })).toBeVisible();
    await waitFor(() => expect(client.isFetching()).toBe(0));
    expect(imported).toEqual(["xrt"]);
    expect(reportError).not.toHaveBeenCalled();
  });

  it("is waited for until the menu says so, when its module was just switched on", async () => {
    let on = false;
    let answer = (): void => undefined;
    const menu = new Promise<void>((resolve) => {
      answer = resolve;
    });
    runtimeBackend()();
    const entry = {
      module: "xrt",
      version: "0.1.0",
      entry: "/api/v1/frontend-modules/xrt/0.1.0/index.js",
      integrity: await sha384Sri(BYTES),
      pages: ["/xrt"],
    };
    server.use(
      http.get("/api/v1/meta/frontend-modules", () =>
        HttpResponse.json({
          modules: on ? [entry] : [],
          signing: { required: false, key_id: null, public_key: null },
        }),
      ),
      http.get("/api/v1/meta/navigation", async () => {
        if (on) await menu;
        return HttpResponse.json({ navigation: [], enabled_modules: on ? ["xrt"] : [] });
      }),
    );
    const client = open("/xrt");
    expect(await screen.findByText("Page not found.")).toBeVisible();

    on = true;
    await act(async () => {
      void client.invalidateQueries({ queryKey: frontendModulesKeys.all });
      void client.invalidateQueries({ queryKey: navigationKeys.all });
    });
    // The code is in, but the menu has not said yet that the module is on.
    await waitFor(() => expect(imported).toEqual(["xrt"]));
    await waitFor(() => expect(client.isFetching({ queryKey: frontendModulesKeys.all })).toBe(0));
    expect(screen.getByText("Loading page…")).toBeVisible();
    expect(screen.queryByText("Page not found.")).not.toBeInTheDocument();
    answer();
    expect(await screen.findByRole("heading", { name: "XRT board" })).toBeVisible();
  });

  it("is known by its routes when the module failed, outside the menu too", async () => {
    runtimeBackend({
      integrity: await sha384Sri(new Uint8Array([1])),
      entry: { routes: ["/xrt", "/app/xrt/board/:id"] },
    })();
    open("/app/xrt/board/7");

    expect(await screen.findByText("This module failed to load.")).toBeVisible();
    expect(screen.queryByText("Page not found.")).not.toBeInTheDocument();
  });

  it("names the modules that have to be installed before its own loads", async () => {
    runtimeBackend({ entry: { depends: ["inventory"], missing_depends: ["inventory"] } })();
    open("/xrt");

    // The page says it too, not only the message that pops up.
    const title = await screen.findByText("This module failed to load.");
    expect(title.closest('[role="alert"]')).toHaveTextContent(
      "Module xrt needs modules that are not installed: inventory.",
    );
    expect(imported).toEqual([]);
  });

  it("offers to ask again when the menu does not answer", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    runtimeBackend()();
    let asked = 0;
    server.use(
      http.get("/api/v1/meta/navigation", async () => {
        asked += 1;
        // The first request hangs.
        if (asked === 1) await new Promise(() => undefined);
        return HttpResponse.json({ navigation: [], enabled_modules: ["xrt"] });
      }),
    );
    open("/xrt");
    await waitFor(() => expect(frontendRegistry.hasModule("xrt")).toBe(true));
    expect(screen.getByText("Loading page…")).toBeVisible();

    await act(() => vi.advanceTimersByTimeAsync(PAGE_WAIT_LIMIT_MS));
    expect(screen.getByText("This page is taking longer than usual to load.")).toBeVisible();
    const { default: userEvent } = await import("@testing-library/user-event");
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime.bind(vi) });
    await user.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByRole("heading", { name: "XRT board" })).toBeVisible();
    expect(asked).toBe(2);
    vi.useRealTimers();
  });

  it("waits for the menu of the company that was switched to", async () => {
    runtimeBackend()();
    let company = "tenant-1";
    let answer = (): void => undefined;
    const menu = new Promise<void>((resolve) => {
      answer = resolve;
    });
    server.use(
      http.get("/api/v1/meta/navigation", async () => {
        if (company === "tenant-1") {
          return HttpResponse.json({ navigation: [], enabled_modules: ["xrt"] });
        }
        await menu;
        return HttpResponse.json({ navigation: [], enabled_modules: [] });
      }),
    );
    open("/xrt");
    expect(await screen.findByRole("heading", { name: "XRT board" })).toBeVisible();

    company = "tenant-2";
    act(() => useSessionStore.setState({ tenantId: company }));
    // The module is on in the company left behind; this one has not said yet.
    expect(screen.getByText("Loading page…")).toBeVisible();
    expect(screen.queryByRole("heading", { name: "XRT board" })).not.toBeInTheDocument();
    answer();
    expect(await screen.findByText("Page not found.")).toBeVisible();
  });

  it.each([
    ["on", ["xrt"]],
    ["off", []],
  ])("shows nothing of itself before the menu says it is %s", async (state, enabled) => {
    let answer = (): void => undefined;
    const menu = new Promise<void>((resolve) => {
      answer = resolve;
    });
    runtimeBackend()();
    server.use(
      http.get("/api/v1/meta/navigation", async () => {
        await menu;
        return HttpResponse.json({ navigation: [], enabled_modules: enabled });
      }),
    );
    open("/xrt");

    await waitFor(() => expect(frontendRegistry.hasModule("xrt")).toBe(true));
    expect(screen.getByText("Loading page…")).toBeVisible();
    expect(screen.queryByRole("heading", { name: "XRT board" })).not.toBeInTheDocument();
    answer();
    expect(
      state === "on"
        ? await screen.findByRole("heading", { name: "XRT board" })
        : await screen.findByText("Page not found."),
    ).toBeVisible();
  });

  it("keeps what is typed in it when the menu is asked for again in another language", async () => {
    runtimeBackend()();
    let asked = 0;
    server.use(
      http.get("/api/v1/meta/navigation", async () => {
        asked += 1;
        // The menu in the new language never comes.
        if (asked > 1) await new Promise(() => undefined);
        return HttpResponse.json({ navigation: [], enabled_modules: ["xrt"] });
      }),
    );
    open("/xrt");
    const note = await screen.findByLabelText("Note");
    const { default: userEvent } = await import("@testing-library/user-event");
    await userEvent.type(note, "half a sentence");

    act(() => switchLanguage("hu"));
    await waitFor(() => expect(asked).toBe(2));
    expect(screen.getByLabelText("Note")).toHaveValue("half a sentence");
  });

  it.each([
    ["en", "Module xrt could not load: "],
    ["hu", "A(z) xrt modult nem sikerült betölteni: "],
  ])("announces that it could not load, in %s", async (language, message) => {
    runtimeBackend({ integrity: await sha384Sri(new Uint8Array([1])) })();
    open("/", testQueryClient(), language);

    // The reason follows, as the loader words it.
    expect(await screen.findByText((text) => text.startsWith(message))).toBeVisible();
  });

  it("announces the modules that are missing in the reader's language", async () => {
    runtimeBackend({ entry: { depends: ["inventory"], missing_depends: ["inventory"] } })();
    open("/", testQueryClient(), "hu");

    expect(
      await screen.findByText(
        "A(z) xrt modulnak olyan modulokra van szüksége, amelyek nincsenek telepítve: inventory.",
      ),
    ).toBeVisible();
  });

  it.each([
    ["en", "Module xrt failed and was disabled. Reload to try again."],
    [
      "hu",
      "A(z) xrt modul hibát okozott, ezért kikapcsoltuk. Az újrapróbáláshoz töltse újra az oldalt.",
    ],
  ])("announces that its page crashed, in %s", async (language, message) => {
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    bundles.set("xrt", xrt(Exploding));
    runtimeBackend()();
    open("/xrt", testQueryClient(), language);

    expect(await screen.findByText(message)).toBeVisible();
    vi.mocked(console.error).mockRestore();
  });

  it("loads with a dependency that has no frontend of its own", async () => {
    runtimeBackend({ entry: { depends: ["masterdata"] } })();
    open("/xrt");

    expect(await screen.findByRole("heading", { name: "XRT board" })).toBeVisible();
  });
});

describe("a module list that cannot be read", () => {
  const unread = "The list of modules installed at run time could not be read";

  it("is reported and shown to administrators in the Apps page", async () => {
    runtimeBackend({ signing: { required: "yes" }, roles: ["Tenant Admin"] });
    open("/apps");

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(unread);
    expect(alert).toHaveTextContent("Invalid frontend-modules response: signing.required");
    expect(reportError).toHaveBeenCalledWith(expect.any(Error), {
      boundary: "runtime-module-list",
    });
  });

  it("is not shown to someone who cannot act on it", async () => {
    runtimeBackend({ signing: { required: "yes" } });
    open("/apps");

    await waitFor(() => expect(reportError).toHaveBeenCalled());
    expect(await screen.findByRole("heading", { name: "Apps" })).toBeVisible();
    expect(screen.queryByText(new RegExp(unread))).not.toBeInTheDocument();
  });

  it("is written to the console on a live system too", async () => {
    vi.stubEnv("DEV", false);
    const logged = vi.spyOn(console, "error").mockImplementation(() => undefined);
    runtimeBackend({ signing: { required: "yes" } });
    open("/");

    await waitFor(() =>
      expect(logged).toHaveBeenCalledWith(
        "[JustERP] The list of run-time modules could not be read.",
        expect.any(Error),
      ),
    );
    logged.mockRestore();
    vi.unstubAllEnvs();
  });
});
