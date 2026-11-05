import type {
  FrontendAction,
  FrontendModule,
  FrontendNavigationEntry,
  FrontendRoute,
  SlotComponent,
  WidgetComponent,
} from "./define-module.js";

/**
 * Standard slot names every module may target (ARCHITECTURE.md §17.4).
 * `{entity}` is an entity key such as `test.Customer`; `{tabId}` is the id of
 * a `tab` layout element.
 */
export const STANDARD_SLOT_NAMES: readonly string[] = [
  "{entity}.form.header",
  "{entity}.form.sidebar",
  "{entity}.form.footer",
  "{entity}.form.actions",
  "{entity}.form.tab:{tabId}",
  "{entity}.list.toolbar",
  "{entity}.list.row_actions",
  "app.dashboard.widgets",
  "app.navbar.right",
  "app.header.actions",
  "app.mobile.tabs",
];

const ENTITY_KEY_PATTERN = "[A-Za-z_][\\w]*\\.[A-Za-z_][\\w]*";
const ENTITY_SLOT_SUFFIX =
  "(?:form\\.header|form\\.sidebar|form\\.footer|form\\.actions|form\\.tab:[\\w-]+|list\\.toolbar|list\\.row_actions)";
const ENTITY_SLOT_PATTERN = new RegExp(`^${ENTITY_KEY_PATTERN}\\.(?:${ENTITY_SLOT_SUFFIX})$`);
const TEMPLATE_SLOT_PATTERN = new RegExp(`^\\{entity\\}\\.(?:${ENTITY_SLOT_SUFFIX})$`);

/** True for the `app.*` shell slots (dashboard, navbar, header actions, mobile tabs) and `{entity}.*` slots. */
export function isStandardSlotName(name: string): boolean {
  return (
    name === "app.dashboard.widgets" ||
    name === "app.navbar.right" ||
    name === "app.header.actions" ||
    name === "app.mobile.tabs" ||
    ENTITY_SLOT_PATTERN.test(name) ||
    // Generic contributions serve every entity (e.g. the import/export
    // list toolbar): `{entity}.list.toolbar` matches all lists.
    TEMPLATE_SLOT_PATTERN.test(name)
  );
}

/**
 * Generic template for a concrete entity slot, or `null` when the slot is
 * not entity-scoped. `test.Customer.list.toolbar` maps to
 * `{entity}.list.toolbar`, so one module contribution can serve every
 * entity's region without enumerating entities it must not know.
 */
export function templateSlotName(name: string): string | null {
  const match = new RegExp(`^(${ENTITY_KEY_PATTERN})\\.(${ENTITY_SLOT_SUFFIX})$`).exec(name);
  if (match === null) return null;
  return `{entity}.${match[2]}`;
}

/** A slot contribution with the module that registered it (stable render key). */
export interface SlotEntry {
  module: string;
  component: SlotComponent;
}

/**
 * Registries for frontend extensions: widgets, slots, routes, actions and
 * navigation (ARCHITECTURE.md §17.4).
 *
 * Modules register in dependency order. Registration validates standard slot
 * names and duplicate keys with errors that name both modules, so a conflict
 * can be fixed without guessing.
 *
 * Modules disabled for the tenant are filtered out at read time via
 * {@link setEnabledModules}. The navigation endpoint does not exist yet, so
 * the shell passes the enabled list explicitly (ARCHITECTURE.md §17.5).
 */
export class FrontendRegistry {
  private modules: FrontendModule[] = [];
  private moduleNames = new Set<string>();
  private widgetOwners = new Map<string, string>();
  private routeOwners = new Map<string, string>();
  private actionOwners = new Map<string, string>();
  private navigationOwners = new Map<string, string>();
  private typeDefaults = new Map<string, WidgetComponent>();
  private enabled: Set<string> | null = null;
  private availableFeatures: Set<string> | null = null;
  private version = 0;
  private listeners = new Set<() => void>();

  /**
   * Subscribe to registry changes (module registered, enabled list changed).
   * The returned function unsubscribes. Bound per instance for
   * `useSyncExternalStore`.
   */
  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  /** Monotonic version bumped on every change. Bound per instance. */
  getVersion = (): number => this.version;

  private bump(): void {
    this.version += 1;
    for (const listener of this.listeners) listener();
  }

  /** True when a module with `name` is registered. */
  hasModule(name: string): boolean {
    return this.moduleNames.has(name);
  }

  /**
   * Remove one module and every ownership claim it holds (widgets,
   * routes, actions, navigation), so a newer runtime bundle can replace
   * the build-time module of the same name. Returns false when nothing
   * was registered under `name`.
   */
  unregisterModule(name: string): boolean {
    const index = this.modules.findIndex((mod) => mod.name === name);
    if (index === -1) return false;
    this.modules.splice(index, 1);
    this.moduleNames.delete(name);
    for (const owners of [
      this.widgetOwners,
      this.routeOwners,
      this.actionOwners,
      this.navigationOwners,
    ]) {
      for (const [key, owner] of [...owners]) {
        if (owner === name) owners.delete(key);
      }
    }
    this.bump();
    return true;
  }

  /** Register one module definition. Throws on invalid or duplicate keys. */
  registerModule(mod: FrontendModule): void {
    if (typeof mod.name !== "string" || mod.name.length === 0) {
      throw new Error('Frontend module must have a non-empty string "name".');
    }
    if (this.moduleNames.has(mod.name)) {
      throw new Error(
        `Duplicate frontend module "${mod.name}". Each module may register only once.`,
      );
    }
    this.checkWidgets(mod);
    this.checkSlots(mod);
    this.checkRoutes(mod);
    this.checkActions(mod);
    this.checkNavigation(mod);
    this.moduleNames.add(mod.name);
    this.modules.push(mod);
    this.bump();
  }

  private checkWidgets(mod: FrontendModule): void {
    for (const key of Object.keys(mod.widgets ?? {})) {
      if (key.length === 0) {
        throw new Error(
          `Empty widget key in frontend module "${mod.name}". Widget keys are "entity.field", e.g. "test.Customer.loyalty_tier".`,
        );
      }
      const owner = this.widgetOwners.get(key);
      if (owner !== undefined) {
        throw new Error(
          `Duplicate widget "${key}" registered by frontend modules "${owner}" and "${mod.name}". Each widget key may be registered only once.`,
        );
      }
      this.widgetOwners.set(key, mod.name);
    }
  }

  private checkSlots(mod: FrontendModule): void {
    for (const name of Object.keys(mod.slots ?? {})) {
      if (!isStandardSlotName(name)) {
        throw new Error(
          `Unknown slot "${name}" in frontend module "${mod.name}". ` +
            `Standard slot names: ${STANDARD_SLOT_NAMES.join(", ")}.`,
        );
      }
    }
  }

  private checkRoutes(mod: FrontendModule): void {
    for (const route of mod.routes ?? []) {
      if (!route.path.startsWith("/")) {
        throw new Error(
          `Route path "${route.path}" in frontend module "${mod.name}" must start with "/".`,
        );
      }
      const owner = this.routeOwners.get(route.path);
      if (owner !== undefined) {
        throw new Error(
          `Duplicate route path "${route.path}" registered by frontend modules "${owner}" and "${mod.name}". Each route path may be registered only once.`,
        );
      }
      this.routeOwners.set(route.path, mod.name);
    }
  }

  private actionKey(action: FrontendAction): string {
    return `${action.entity} ${action.placement} "${action.label}"`;
  }

  private checkActions(mod: FrontendModule): void {
    for (const action of mod.actions ?? []) {
      if (
        action.entity.length === 0 ||
        action.placement.length === 0 ||
        action.label.length === 0
      ) {
        throw new Error(
          `Action in frontend module "${mod.name}" needs a non-empty "entity", "placement" and "label".`,
        );
      }
      const key = this.actionKey(action);
      const owner = this.actionOwners.get(key);
      if (owner !== undefined) {
        throw new Error(
          `Duplicate action ${key} registered by frontend modules "${owner}" and "${mod.name}". Each entity + placement + label may be registered only once.`,
        );
      }
      this.actionOwners.set(key, mod.name);
    }
  }

  private checkNavigation(mod: FrontendModule): void {
    for (const entry of mod.navigation ?? []) {
      if (entry.section.length === 0 || entry.label.length === 0) {
        throw new Error(
          `Navigation entry in frontend module "${mod.name}" needs a non-empty "section" and "label".`,
        );
      }
      if (!entry.path.startsWith("/")) {
        throw new Error(
          `Navigation path "${entry.path}" in frontend module "${mod.name}" must start with "/".`,
        );
      }
      const owner = this.navigationOwners.get(entry.path);
      if (owner !== undefined) {
        throw new Error(
          `Duplicate navigation path "${entry.path}" registered by frontend modules "${owner}" and "${mod.name}". Each navigation path may be registered only once.`,
        );
      }
      this.navigationOwners.set(entry.path, mod.name);
    }
  }

  /**
   * Register the default widget for a field type (e.g. `data` -> `Input`).
   * Type defaults are never filtered by {@link setEnabledModules}.
   */
  registerTypeDefault(fieldType: string, component: WidgetComponent): void {
    this.typeDefaults.set(fieldType, component);
    this.bump();
  }

  /**
   * Limit reads to the given module names. Pass `null` (the default) to
   * enable every registered module. Unknown names match nothing.
   */
  setEnabledModules(names: readonly string[] | null): void {
    const next = names === null ? null : new Set(names);
    if (next === null && this.enabled === null) return;
    if (
      next !== null &&
      this.enabled !== null &&
      next.size === this.enabled.size &&
      [...next].every((name) => (this.enabled as Set<string>).has(name))
    ) {
      return;
    }
    this.enabled = next;
    this.bump();
  }

  /** Enabled module names, or `null` when every module is enabled. */
  getEnabledModules(): string[] | null {
    return this.enabled === null ? null : [...this.enabled];
  }

  isEnabled(name: string): boolean {
    return this.enabled === null || this.enabled.has(name);
  }

  /**
   * Limit feature-gated contributions to the given feature ids. Pass
   * `null` (the default) when every feature is available — e.g. before
   * `GET /api/v1/meta/features` answers. Contributions without a
   * `feature` are never filtered. Unknown ids match nothing.
   */
  setAvailableFeatures(ids: readonly string[] | null): void {
    const next = ids === null ? null : new Set(ids);
    if (next === null && this.availableFeatures === null) return;
    if (
      next !== null &&
      this.availableFeatures !== null &&
      next.size === this.availableFeatures.size &&
      [...next].every((id) => (this.availableFeatures as Set<string>).has(id))
    ) {
      return;
    }
    this.availableFeatures = next;
    this.bump();
  }

  /** Available feature ids, or `null` when every feature is available. */
  getAvailableFeatures(): string[] | null {
    return this.availableFeatures === null ? null : [...this.availableFeatures];
  }

  isFeatureAvailable(feature: string | undefined): boolean {
    if (feature === undefined) return true;
    return this.availableFeatures === null || this.availableFeatures.has(feature);
  }

  /** Names of all registered modules, in registration (dependency) order. */
  getModuleNames(): string[] {
    return this.modules.map((mod) => mod.name);
  }

  /**
   * Resolve the widget for a field: the `entity.field` override first, then
   * the field type default. Returns `undefined` when neither is registered
   * or the owning module is disabled.
   */
  resolveWidget(entity: string, field: string, fieldType: string): WidgetComponent | undefined {
    const key = `${entity}.${field}`;
    const owner = this.widgetOwners.get(key);
    if (owner !== undefined && this.isEnabled(owner)) {
      return this.modules.find((mod) => mod.name === owner)?.widgets?.[key];
    }
    return this.typeDefaults.get(fieldType);
  }

  /**
   * Slot contributions for `name`, in module registration order.
   * Generic `{entity}.*` contributions (e.g. `{entity}.list.toolbar`)
   * apply to every entity's matching region alongside exact matches.
   */
  getSlot(name: string): SlotEntry[] {
    const entries: SlotEntry[] = [];
    const template = templateSlotName(name);
    for (const mod of this.modules) {
      if (!this.isEnabled(mod.name)) continue;
      const found = mod.slots?.[name];
      if (found !== undefined) {
        const components = Array.isArray(found) ? found : [found];
        for (const component of components) entries.push({ module: mod.name, component });
      }
      if (template !== null && template !== name) {
        const generic = mod.slots?.[template];
        if (generic !== undefined) {
          const components = Array.isArray(generic) ? generic : [generic];
          for (const component of components) entries.push({ module: mod.name, component });
        }
      }
    }
    return entries;
  }

  /**
   * Routes of all enabled modules with an available feature, in module
   * registration order. Slot contributions need no feature filter:
   * they already come only from modules present in the build and
   * enabled for the tenant (§9.12).
   */
  getRoutes(): FrontendRoute[] {
    return this.modules
      .filter((mod) => this.isEnabled(mod.name))
      .flatMap((mod) => mod.routes ?? [])
      .filter((route) => this.isFeatureAvailable(route.feature));
  }

  /**
   * Actions of all enabled modules, in module registration order.
   * Pass `entity` (and optionally `placement`) to narrow to one surface.
   */
  getActions(entity?: string, placement?: string): FrontendAction[] {
    return this.modules
      .filter((mod) => this.isEnabled(mod.name))
      .flatMap((mod) => mod.actions ?? [])
      .filter((action) => this.isFeatureAvailable(action.feature))
      .filter(
        (action) =>
          (entity === undefined || action.entity === entity) &&
          (placement === undefined || action.placement === placement),
      );
  }

  /** Navigation entries of enabled modules with an available feature, in module order. */
  getNavigation(): FrontendNavigationEntry[] {
    return this.modules
      .filter((mod) => this.isEnabled(mod.name))
      .flatMap((mod) => mod.navigation ?? [])
      .filter((entry) => this.isFeatureAvailable(entry.feature));
  }
}

/** Process-wide registry used by `<Slot>` and `useWidget` by default. */
export const frontendRegistry = new FrontendRegistry();
