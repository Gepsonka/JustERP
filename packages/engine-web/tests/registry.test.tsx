import type { JSX } from "react";
import { beforeEach, describe, expect, it } from "vitest";
import type {
  FrontendActionApi,
  FrontendModule,
  SlotProps,
  WidgetProps,
} from "../src/define-module.js";
import { defineFrontendModule } from "../src/define-module.js";
import { FrontendRegistry, isStandardSlotName } from "../src/registry.js";

function TextWidget({ value }: WidgetProps): JSX.Element {
  return <span>{typeof value === "string" ? value : ""}</span>;
}

function OtherWidget({ value }: WidgetProps): JSX.Element {
  return <em>{typeof value === "string" ? value : ""}</em>;
}

function SidebarA({ doc }: SlotProps): JSX.Element {
  return <aside>{typeof doc === "string" ? doc : ""} A</aside>;
}

function SidebarB(): JSX.Element {
  return <aside>B</aside>;
}

let registry: FrontendRegistry;

beforeEach(() => {
  registry = new FrontendRegistry();
});

describe("isStandardSlotName", () => {
  it.each([
    "crm.Customer.form.header",
    "crm.Customer.form.sidebar",
    "crm.Customer.form.footer",
    "sales.SalesOrder.form.actions",
    "sales.SalesOrder.form.tab:tab_details",
    "sales.SalesOrder.list.toolbar",
    "sales.SalesOrder.list.row_actions",
    "app.dashboard.widgets",
    "app.navbar.right",
    "app.header.actions",
    "app.mobile.tabs",
    // Generic contributions serve every entity (issue #223).
    "{entity}.form.header",
    "{entity}.form.footer",
    "{entity}.form.actions",
    "{entity}.list.toolbar",
    "{entity}.list.row_actions",
  ])("accepts %s", (name) => {
    expect(isStandardSlotName(name)).toBe(true);
  });

  it.each([
    "",
    "form.header",
    "crm.Customer.form.unknown",
    "crm.Customer.detail.header",
    "app.unknown.slot",
    "crm.Customer.form.tab:",
    "crm.Customer.list.toolbar.extra",
  ])("rejects %s", (name) => {
    expect(isStandardSlotName(name)).toBe(false);
  });
});

describe("registerModule validation", () => {
  it("rejects a module without a name", () => {
    expect(() => registry.registerModule(defineFrontendModule({ name: "" }))).toThrow(
      /non-empty string "name"/,
    );
  });

  it("rejects registering the same module twice", () => {
    registry.registerModule(defineFrontendModule({ name: "core" }));
    expect(() => registry.registerModule(defineFrontendModule({ name: "core" }))).toThrow(
      /Duplicate frontend module "core"/,
    );
  });

  it("rejects unknown slot names with the standard list", () => {
    expect(() =>
      registry.registerModule(
        defineFrontendModule({
          name: "loyalty",
          slots: { "crm.Customer.detail.header": [SidebarA] },
        }),
      ),
    ).toThrow(/Unknown slot "crm\.Customer\.detail\.header".*Standard slot names:/);
  });

  it("rejects duplicate widgets, naming both modules", () => {
    registry.registerModule(
      defineFrontendModule({
        name: "loyalty",
        widgets: { "crm.Customer.loyalty_tier": TextWidget },
      }),
    );
    expect(() =>
      registry.registerModule(
        defineFrontendModule({
          name: "other",
          widgets: { "crm.Customer.loyalty_tier": OtherWidget },
        }),
      ),
    ).toThrow(/Duplicate widget "crm\.Customer\.loyalty_tier" registered by.*loyalty.*other/);
  });

  it("rejects duplicate routes and routes without a leading slash", () => {
    registry.registerModule(
      defineFrontendModule({
        name: "loyalty",
        routes: [{ path: "/loyalty", component: SidebarB }],
      }),
    );
    expect(() =>
      registry.registerModule(
        defineFrontendModule({
          name: "other",
          routes: [{ path: "/loyalty", component: SidebarB }],
        }),
      ),
    ).toThrow(/Duplicate route path "\/loyalty".*loyalty.*other/);
    expect(() =>
      registry.registerModule(
        defineFrontendModule({
          name: "third",
          routes: [{ path: "loyalty", component: SidebarB }],
        }),
      ),
    ).toThrow(/must start with "\/"/);
  });

  it("rejects duplicate actions for the same entity, placement and label", () => {
    const run = (_doc: unknown, _api: FrontendActionApi): void => {};
    registry.registerModule(
      defineFrontendModule({
        name: "loyalty",
        actions: [{ entity: "crm.Customer", label: "Adjust points", placement: "form.menu", run }],
      }),
    );
    expect(() =>
      registry.registerModule(
        defineFrontendModule({
          name: "other",
          actions: [
            { entity: "crm.Customer", label: "Adjust points", placement: "form.menu", run },
          ],
        }),
      ),
    ).toThrow(/Duplicate action crm\.Customer form\.menu "Adjust points"/);
  });

  it("rejects duplicate navigation paths", () => {
    registry.registerModule(
      defineFrontendModule({
        name: "loyalty",
        navigation: [{ section: "Sales", label: "Loyalty", path: "/loyalty" }],
      }),
    );
    expect(() =>
      registry.registerModule(
        defineFrontendModule({
          name: "other",
          navigation: [{ section: "Sales", label: "Other", path: "/loyalty" }],
        }),
      ),
    ).toThrow(/Duplicate navigation path "\/loyalty"/);
  });
});

describe("widget resolution", () => {
  it("prefers the entity.field override over the type default", () => {
    registry.registerTypeDefault("select", OtherWidget);
    registry.registerModule(
      defineFrontendModule({
        name: "loyalty",
        widgets: { "crm.Customer.loyalty_tier": TextWidget },
      }),
    );

    expect(registry.resolveWidget("crm.Customer", "loyalty_tier", "select")).toBe(TextWidget);
    expect(registry.resolveWidget("crm.Customer", "other_field", "select")).toBe(OtherWidget);
    expect(registry.resolveWidget("crm.Customer", "other_field", "data")).toBeUndefined();
  });
});

describe("slots", () => {
  it("returns contributions in module registration order", () => {
    registry.registerModule(
      defineFrontendModule({
        name: "first",
        slots: { "crm.Customer.form.sidebar": [SidebarA] },
      }),
    );
    registry.registerModule(
      defineFrontendModule({
        name: "second",
        slots: { "crm.Customer.form.sidebar": SidebarB },
      }),
    );

    expect(registry.getSlot("crm.Customer.form.sidebar")).toEqual([
      { module: "first", component: SidebarA },
      { module: "second", component: SidebarB },
    ]);
    expect(registry.getSlot("crm.Customer.form.footer")).toEqual([]);
  });

  it("serves generic {entity}.* contributions to every entity", () => {
    registry.registerModule(
      defineFrontendModule({
        name: "transfers",
        slots: { "{entity}.list.toolbar": SidebarB },
      }),
    );
    registry.registerModule(
      defineFrontendModule({
        name: "specific",
        slots: { "crm.Customer.list.toolbar": [SidebarA] },
      }),
    );

    // Module registration order dominates; exact and generic both apply.
    expect(registry.getSlot("crm.Customer.list.toolbar")).toEqual([
      { module: "transfers", component: SidebarB },
      { module: "specific", component: SidebarA },
    ]);
    expect(registry.getSlot("sales.SalesOrder.list.toolbar")).toEqual([
      { module: "transfers", component: SidebarB },
    ]);
    expect(registry.getSlot("crm.Customer.list.row_actions")).toEqual([]);
  });
});

describe("enabled modules", () => {
  const loyaltyModule: FrontendModule = defineFrontendModule({
    name: "loyalty",
    widgets: { "crm.Customer.loyalty_tier": TextWidget },
    slots: { "crm.Customer.form.sidebar": [SidebarA] },
    routes: [{ path: "/loyalty", component: SidebarB }],
    actions: [
      {
        entity: "crm.Customer",
        label: "Adjust points",
        placement: "form.menu",
        run: (): void => {},
      },
    ],
    navigation: [{ section: "Sales", label: "Loyalty", path: "/loyalty" }],
  });

  beforeEach(() => {
    registry.registerTypeDefault("select", OtherWidget);
    registry.registerModule(defineFrontendModule({ name: "core" }));
    registry.registerModule(loyaltyModule);
  });

  it("exposes every module by default", () => {
    expect(registry.getModuleNames()).toEqual(["core", "loyalty"]);
    expect(registry.getEnabledModules()).toBeNull();
  });

  it("filters widgets, slots, routes, actions and navigation by enabled modules", () => {
    registry.setEnabledModules(["core"]);

    expect(registry.resolveWidget("crm.Customer", "loyalty_tier", "select")).toBe(OtherWidget);
    expect(registry.getSlot("crm.Customer.form.sidebar")).toEqual([]);
    expect(registry.getRoutes()).toEqual([]);
    expect(registry.getActions("crm.Customer")).toEqual([]);
    expect(registry.getNavigation()).toEqual([]);
    expect(registry.getEnabledModules()).toEqual(["core"]);
  });

  it("restores everything when reset to null", () => {
    registry.setEnabledModules(["core"]);
    registry.setEnabledModules(null);

    expect(registry.resolveWidget("crm.Customer", "loyalty_tier", "select")).toBe(TextWidget);
    expect(registry.getSlot("crm.Customer.form.sidebar")).toHaveLength(1);
    expect(registry.getRoutes()).toHaveLength(1);
    expect(registry.getActions("crm.Customer")).toHaveLength(1);
    expect(registry.getNavigation()).toHaveLength(1);
  });

  it("narrows actions by entity and placement", () => {
    expect(registry.getActions("crm.Customer", "form.menu")).toHaveLength(1);
    expect(registry.getActions("crm.Customer", "list.row_actions")).toEqual([]);
    expect(registry.getActions("sales.SalesOrder")).toEqual([]);
  });
});

describe("cross-module extension without touching core", () => {
  it("a module adds a widget, slot component, route and action", () => {
    registry.registerModule(defineFrontendModule({ name: "core" }));
    registry.registerModule(
      defineFrontendModule({
        name: "loyalty",
        widgets: { "crm.Customer.loyalty_tier": TextWidget },
        slots: { "crm.Customer.form.sidebar": [SidebarA] },
        routes: [{ path: "/loyalty", component: SidebarB, permission: "loyalty.PointEntry:read" }],
        actions: [
          {
            entity: "crm.Customer",
            label: "Adjust points",
            placement: "form.menu",
            visible: (_doc, user) => user.hasRole("Loyalty Manager"),
            run: (): void => {},
          },
        ],
        navigation: [{ section: "Sales", label: "Loyalty", path: "/loyalty", icon: "Gift" }],
      }),
    );

    expect(registry.resolveWidget("crm.Customer", "loyalty_tier", "select")).toBe(TextWidget);
    expect(registry.getSlot("crm.Customer.form.sidebar")).toEqual([
      { module: "loyalty", component: SidebarA },
    ]);
    expect(registry.getRoutes().map((route) => route.path)).toEqual(["/loyalty"]);
    expect(registry.getActions("crm.Customer").map((action) => action.label)).toEqual([
      "Adjust points",
    ]);
    expect(registry.getNavigation()).toEqual([
      { section: "Sales", label: "Loyalty", path: "/loyalty", icon: "Gift" },
    ]);
  });
});

describe("unregisterModule", () => {
  it("removes the module and every ownership claim it holds", () => {
    registry.registerModule(defineFrontendModule({ name: "core" }));
    registry.registerModule(
      defineFrontendModule({
        name: "loyalty",
        widgets: { "crm.Customer.loyalty_tier": TextWidget },
        routes: [{ path: "/loyalty", component: SidebarB }],
        navigation: [{ section: "Sales", label: "Loyalty", path: "/loyalty" }],
      }),
    );
    expect(registry.hasModule("loyalty")).toBe(true);

    expect(registry.unregisterModule("loyalty")).toBe(true);

    expect(registry.hasModule("loyalty")).toBe(false);
    expect(registry.getModuleNames()).toEqual(["core"]);
    // Freed keys register again without duplicate errors.
    expect(registry.resolveWidget("crm.Customer", "loyalty_tier", "select")).toBeUndefined();
    expect(registry.getRoutes()).toEqual([]);
    expect(registry.getNavigation()).toEqual([]);
    registry.registerModule(
      defineFrontendModule({
        name: "loyalty",
        widgets: { "crm.Customer.loyalty_tier": OtherWidget },
        routes: [{ path: "/loyalty", component: SidebarB }],
      }),
    );
    expect(registry.resolveWidget("crm.Customer", "loyalty_tier", "select")).toBe(OtherWidget);
  });

  it("returns false when nothing was registered under the name", () => {
    expect(registry.unregisterModule("ghost")).toBe(false);
  });
});
