import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, type RenderOptions } from "@testing-library/react";
import type { JSX, ReactElement, ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { frontendRegistry, useSessionStore } from "@justerp/engine";
import { registerDefaultWidgets } from "@justerp/ui";

export interface RenderWithProvidersOptions extends Omit<RenderOptions, "wrapper"> {
  route?: string;
}

/**
 * View-test renderer: fresh query client (no retries, stable cache),
 * in-memory routing, default widgets and a signed-in session. Auth flows
 * mock the Supabase module instead (see `src/app/auth.test.tsx`).
 */
export function renderWithProviders(
  ui: ReactElement,
  { route = "/", ...options }: RenderWithProvidersOptions = {},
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
        <MemoryRouter initialEntries={[route]}>{children}</MemoryRouter>
      </QueryClientProvider>
    );
  }
  return render(ui, { wrapper: Wrapper, ...options });
}
