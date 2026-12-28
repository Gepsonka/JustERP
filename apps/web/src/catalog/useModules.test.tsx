import { featureKeys, frontendModulesKeys, navigationKeys } from "@justerp/engine";
import { QueryClientProvider, useQuery, type QueryClient } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import type { JSX, ReactNode } from "react";
import { describe, expect, it } from "vitest";
import { server } from "../test/msw/server.js";
import { testQueryClient } from "../test/render.js";
import { useDisableModule, useEnableModule, usePlatformJobResult } from "./useModules.js";

/** What decides which pages there are: the menu, the run-time modules and the features. */
const KEYS = [navigationKeys.forLanguage("en"), frontendModulesKeys.all, featureKeys.all];

/**
 * The three queries, answering how many modules were changed when each was asked. The first
 * answers of all are held back until `arrive`, as on a server that is still working on them.
 */
function setUp() {
  let changes = 0;
  let arrive = (): void => undefined;
  const held = new Promise<void>((resolve) => {
    arrive = resolve;
  });
  server.use(
    http.post("/api/v1/modules/:name/:action", () => {
      changes += 1;
      return HttpResponse.json({
        requested: "xrt",
        target: "xrt",
        to_enable: ["xrt"],
        to_disable: ["xrt"],
        already_enabled: [],
        applied: true,
      });
    }),
  );
  const client: QueryClient = testQueryClient();
  function Wrapper({ children }: { children: ReactNode }): JSX.Element {
    return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
  }
  const { result } = renderHook(
    () => {
      const answers = KEYS.map(
        (queryKey) =>
          // eslint-disable-next-line react-hooks/rules-of-hooks -- a fixed list of keys
          useQuery({
            queryKey,
            queryFn: async () => {
              const seen = changes;
              if (seen === 0) await held;
              return seen;
            },
          }).data,
      );
      return {
        answers,
        enable: useEnableModule(),
        disable: useDisableModule(),
        jobDone: usePlatformJobResult(),
      };
    },
    { wrapper: Wrapper },
  );
  return {
    result,
    arrive: () => arrive(),
    change: () => {
      changes += 1;
    },
  };
}

describe("after a module changed, the pages of the app are asked for again", () => {
  it.each(["enable", "disable", "job"] as const)("%s", async (how) => {
    const { result, arrive, change } = setUp();

    // The first answers are still on their way: they are from before, and must not be taken.
    await act(async () => {
      if (how === "enable") await result.current.enable.mutateAsync("xrt");
      if (how === "disable") {
        await result.current.disable.mutateAsync({ name: "xrt", force: false });
      }
      if (how === "job") {
        change();
        result.current.jobDone({
          id: "j1",
          operation: "install",
          module: "xrt",
          state: "succeeded",
          error: null,
        } as never);
      }
    });
    await act(async () => arrive());

    await waitFor(() => expect(result.current.answers).toEqual([1, 1, 1]));
  });
});
