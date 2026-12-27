import {
  frontendRegistry,
  I18nProvider,
  loadMessages,
  useI18n,
  useSessionStore,
  type Catalog,
} from "@justerp/engine";
import { registerDefaultWidgets } from "@justerp/ui";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, type RenderOptions } from "@testing-library/react";
import type { JSX, ReactElement, ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";

export interface RenderWithProvidersOptions extends Omit<RenderOptions, "wrapper"> {
  route?: string;
  language?: string;
  /** False leaves the session store empty, like a fresh page load. */
  signedIn?: boolean;
  /** Pass one to refetch from the test, like a live update does. */
  queryClient?: QueryClient;
}

/**
 * View-test renderer: fresh query client (no retries, stable cache),
 * in-memory routing, default widgets and a signed-in session. Auth flows
 * use the fake auth sidecar instead (see `src/test/msw/auth.ts`).
 */
/** English kernel catalog, preloaded once per test file (see `setup.ts`). */
let testMessages: Catalog | null = null;

export async function preloadTestMessages(): Promise<void> {
  testMessages ??= await loadMessages("en");
}

/**
 * Preloaded English messages for tests that render outside
 * `renderWithProviders` (custom wrappers add their own `I18nProvider`).
 * Empty until `preloadTestMessages` runs in `setup.ts` (`beforeAll`).
 */
export function testI18nMessages(): Catalog {
  return testMessages ?? {};
}

export function testQueryClient(): QueryClient {
  return new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
}

/** English is preloaded; without this, a test in another language could meet raw keys. */
function WhenTextsAreLoaded({ children }: { children: ReactNode }): ReactNode {
  return useI18n().ready ? children : null;
}

export function renderWithProviders(
  ui: ReactElement,
  {
    route = "/",
    language = "en",
    signedIn = true,
    queryClient = testQueryClient(),
    ...options
  }: RenderWithProvidersOptions = {},
): ReturnType<typeof render> {
  registerDefaultWidgets(frontendRegistry);
  if (signedIn) {
    useSessionStore.getState().setSession({
      tenantId: "tenant-1",
      userId: "user-1",
      email: "test@example.com",
      accessToken: "test-token",
    });
  }
  function Wrapper({ children }: { children: ReactNode }): JSX.Element {
    return (
      <QueryClientProvider client={queryClient}>
        <I18nProvider
          initialLanguage={language}
          initialMessages={language === "en" ? (testMessages ?? {}) : undefined}
        >
          <WhenTextsAreLoaded>
            <MemoryRouter initialEntries={[route]}>{children}</MemoryRouter>
          </WhenTextsAreLoaded>
        </I18nProvider>
      </QueryClientProvider>
    );
  }
  return render(ui, { wrapper: Wrapper, ...options });
}
