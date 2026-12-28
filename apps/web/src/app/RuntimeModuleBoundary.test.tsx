import { defineFrontendModule, frontendRegistry } from "@justerp/engine";
import { screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { crashedModules } from "../engine/crashedModules.js";
import { renderWithProviders } from "../test/render.js";
import { wrapRuntimeModule } from "./RuntimeModuleBoundary.js";

function Exploding(): never {
  throw new Error("slot blew up");
}

function Fine(): React.JSX.Element {
  return <p>Sibling module content</p>;
}

afterEach(() => {
  frontendRegistry.unregisterModule("xrt");
  crashedModules.clear();
  vi.unstubAllEnvs();
});

describe("wrapRuntimeModule", () => {
  it("disables a crashing runtime module without breaking siblings", async () => {
    vi.stubEnv("DEV", false);
    const wrapped = wrapRuntimeModule(
      defineFrontendModule({
        name: "xrt",
        routes: [{ path: "/xrt", component: Exploding }],
        slots: { "app.dashboard.widgets": Exploding },
      }),
    );
    frontendRegistry.registerModule(wrapped);
    frontendRegistry.registerModule(defineFrontendModule({ name: "fine" }));

    const RouteComponent = wrapped.routes?.[0]?.component as () => React.JSX.Element;
    const SlotComponent = (
      Array.isArray(wrapped.slots?.["app.dashboard.widgets"])
        ? // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
          (wrapped.slots?.["app.dashboard.widgets"] as unknown[])
        : [wrapped.slots?.["app.dashboard.widgets"]]
    )[0] as () => React.JSX.Element;
    renderWithProviders(
      <>
        <RouteComponent />
        <SlotComponent />
        <Fine />
      </>,
    );

    // Both crashing surfaces degrade to the visible module fallback…
    const fallbacks = await screen.findAllByRole("alert");
    expect(fallbacks.length).toBeGreaterThanOrEqual(1);
    expect(fallbacks[0]).toHaveTextContent("Module xrt was disabled");
    // …the module unregisters itself…
    expect(frontendRegistry.hasModule("xrt")).toBe(false);
    expect(frontendRegistry.getModuleNames()).toEqual(["fine"]);
    // …its pages are still known as its own, though both surfaces crashed…
    expect(crashedModules.get("xrt")).toEqual(["/xrt"]);
    // …and the sibling keeps working.
    expect(screen.getByText("Sibling module content")).toBeInTheDocument();
  });
});
