import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, type RenderOptions } from "@testing-library/react";
import type { JSX, ReactElement, ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import {
  frontendRegistry,
  I18nProvider,
  loadMessages,
  useSessionStore,
  type Catalog,
} from "@justerp/engine";
import { registerDefaultWidgets } from "@justerp/ui";

export interface RenderWithProvidersOptions extends Omit<RenderOptions, "wrapper"> {
  route?: string;
  language?: string;
}

/**
 * View-test renderer: fresh query client (no retries, stable cache),
 * in-memory routing, default widgets and a signed-in session. Auth flows
 * mock the Supabase module instead (see `src/app/auth.test.tsx`).
 */
/** English kernel catalog, preloaded once per test file (see `setup.ts`). */
let testMessages: Catalog | null = null;

export async function preloadTestMessages(): Promise<void> {
  if (testMessages === null) {
    testMessages = await loadMessages("en");
  }
}

/**
 * Preloaded English messages for tests that render outside
 * `renderWithProviders` (custom wrappers add their own `I18nProvider`).
 * Empty until `preloadTestMessages` runs in `setup.ts` (`beforeAll`).
 */
export function testI18nMessages(): Catalog {
  return testMessages ?? {};
}

export function renderWithProviders(
  ui: ReactElement,
  { route = "/", language = "en", ...options }: RenderWithProvidersOptions = {},
): ReturnType<typeof render> {
  registerDefaultWidgets(frontendRegistry);
  useSessionStore.getState().setSession({
    tenantId: "tenant-1",
    userId: "user-1",
    email: "test@example.com",
    accessToken: "test-token",
  });
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: Infinity } },
  });

  function Wrapper({ children }: { children: ReactNode }): JSX.Element {
    return (
      <QueryClientProvider client={queryClient}>
        <I18nProvider
          initialLanguage={language}
          initialMessages={language === "en" ? (testMessages ?? {}) : undefined}
        >
          <MemoryRouter initialEntries={[route]}>{children}</MemoryRouter>
        </I18nProvider>
      </QueryClientProvider>
    );
  }
  return render(ui, { wrapper: Wrapper, ...options });
}
