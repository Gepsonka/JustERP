import { cleanup, render, renderHook, screen } from "@testing-library/react";
import { act } from "react";
import type { JSX } from "react";
import { afterEach, describe, expect, it } from "vitest";
import type { SlotProps, WidgetProps } from "@justerp/engine";
import { defineFrontendModule, FrontendRegistry, Slot, useWidget } from "@justerp/engine";

afterEach(() => {
  cleanup();
});

function LoyaltyBadge({ value }: WidgetProps): JSX.Element {
  return <span>{typeof value === "string" ? value : "unknown tier"}</span>;
}

function DefaultSelect({ value }: WidgetProps): JSX.Element {
  return <span>{typeof value === "string" ? value : "default"}</span>;
}

function PointsHistory({ doc }: SlotProps): JSX.Element | null {
  if (typeof doc !== "string") return null;
  return <aside>Points for {doc}</aside>;
}

function TierNote(): JSX.Element {
  return <aside>Tier note</aside>;
}

function sidebarRegistry(): FrontendRegistry {
  const registry = new FrontendRegistry();
  registry.registerTypeDefault("select", DefaultSelect);
  registry.registerModule(defineFrontendModule({ name: "core" }));
  registry.registerModule(
    defineFrontendModule({
      name: "loyalty",
      widgets: { "test.Customer.loyalty_tier": LoyaltyBadge },
      slots: { "test.Customer.form.sidebar": [PointsHistory, TierNote] },
    }),
  );
  return registry;
}

describe("<Slot>", () => {
  it("renders nothing when no enabled module contributes", () => {
    const registry = new FrontendRegistry();
    registry.registerModule(defineFrontendModule({ name: "core" }));

    const { container } = render(<Slot name="test.Customer.form.sidebar" registry={registry} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("renders contributions in module order and passes props through", () => {
    render(<Slot name="test.Customer.form.sidebar" registry={sidebarRegistry()} doc="CUST-1" />);

    expect(screen.getByText("Points for CUST-1")).toBeInTheDocument();
    expect(screen.getByText("Tier note")).toBeInTheDocument();
  });

  it("renders nothing when a contribution does not apply", () => {
    render(<Slot name="test.Customer.form.sidebar" registry={sidebarRegistry()} doc={undefined} />);

    expect(screen.queryByText(/Points for/)).not.toBeInTheDocument();
    expect(screen.getByText("Tier note")).toBeInTheDocument();
  });

  it("hides contributions of disabled modules and shows them again", () => {
    const registry = sidebarRegistry();
    render(<Slot name="test.Customer.form.sidebar" registry={registry} doc="CUST-1" />);
    expect(screen.getByText("Points for CUST-1")).toBeInTheDocument();

    act(() => {
      registry.setEnabledModules(["core"]);
    });
    expect(screen.queryByText("Points for CUST-1")).not.toBeInTheDocument();

    act(() => {
      registry.setEnabledModules(null);
    });
    expect(screen.getByText("Points for CUST-1")).toBeInTheDocument();
  });
});

describe("useWidget", () => {
  it("returns the entity.field override", () => {
    const { result } = renderHook(() =>
      useWidget("test.Customer", "loyalty_tier", "select", sidebarRegistry()),
    );
    expect(result.current).toBe(LoyaltyBadge);
  });

  it("falls back to the field type default", () => {
    const { result } = renderHook(() =>
      useWidget("test.Customer", "customer_name", "select", sidebarRegistry()),
    );
    expect(result.current).toBe(DefaultSelect);
  });

  it("returns undefined when nothing is registered", () => {
    const { result } = renderHook(() =>
      useWidget("test.Customer", "customer_name", "data", sidebarRegistry()),
    );
    expect(result.current).toBeUndefined();
  });

  it("hides the override when the owning module is disabled", () => {
    const registry = sidebarRegistry();
    const { result } = renderHook(() =>
      useWidget("test.Customer", "loyalty_tier", "select", registry),
    );
    expect(result.current).toBe(LoyaltyBadge);

    act(() => {
      registry.setEnabledModules(["core"]);
    });
    expect(result.current).toBe(DefaultSelect);
  });
});
