import type { ComponentType } from "react";
import type { FieldDef } from "./types.js";

/**
 * Props every field widget receives from the metadata renderer.
 *
 * Module authors implement `WidgetComponent` and narrow inside:
 *
 * ```tsx
 * import type { WidgetProps } from "@justerp/engine";
 *
 * export function LoyaltyBadge({ value }: WidgetProps) {
 *   if (typeof value !== "string") return null;
 *   return <span>{value}</span>;
 * }
 * ```
 */
export interface WidgetProps {
  /** Field definition from compiled metadata. */
  def: FieldDef;
  /** Current field value. */
  value: unknown;
  /** Write the field value back to the form. */
  onChange: (value: unknown) => void;
  /** True when the document state forbids editing (e.g. submitted). */
  readOnly?: boolean;
  /** True when the widget is temporarily non-interactive. */
  disabled?: boolean;
  /** Validation message to display, if any. */
  error?: string;
  /** Current form values (read-only) for widgets that need a sibling field. */
  formValues?: Record<string, unknown>;
  /**
   * Write another field of the form, for a value that brings others along,
   * such as a customer and their address. Only the form passes it: a widget in
   * a table row or outside a form has none.
   *
   * With `unknown`, the value is still to come: a save before then leaves the
   * field out, and the server decides. The next value for the field ends that.
   */
  setFormValue?: (field: string, value: unknown, options?: { unknown?: boolean }) => void;
  /** Active app language for locale-aware widgets (not the browser default). */
  locale?: string;
}

/** A replacement widget for one field type or one `entity.field`. */
export type WidgetComponent = ComponentType<WidgetProps>;

/**
 * Props every slot component receives. The renderer passes `doc` and `meta`
 * plus any extra props from the `<Slot>` call site. Slot components must
 * return `null` when they do not apply, and must never assume a slot renders
 * only once.
 */
export interface SlotProps {
  /** Current document, if the slot is document-scoped. */
  doc?: unknown;
  /** Compiled entity metadata, if the slot is entity-scoped. */
  meta?: unknown;
  [key: string]: unknown;
}

/** A component injected into a named slot. */
export type SlotComponent = ComponentType<SlotProps>;

/** A page contributed by a module. Loaded lazily by route in the shell. */
export interface FrontendRoute {
  /** Absolute path, e.g. `/loyalty`. Must start with `/`. */
  path: string;
  /** Page component rendered at `path`. */
  component: ComponentType<Record<string, unknown>>;
  /** Permission required to see the route, e.g. `loyalty.PointEntry:read`. */
  permission?: string;
  /**
   * Feature id gating this route (e.g. `views.kanban`). The shell hides
   * the route while the feature is unavailable (§9.12); unset means
   * the route needs no feature beyond its module being enabled.
   */
  feature?: string;
}

/** A navigation entry contributed to the app shell menu. */
export interface FrontendNavigationEntry {
  /** Menu section, e.g. `Sales`. */
  section: string;
  /** Menu label, e.g. `Loyalty`. */
  label: string;
  /** Absolute path the entry links to. Must start with `/`. */
  path: string;
  /**
   * Feature id gating this entry. Hidden while unavailable (§9.12).
   */
  feature?: string;
  /** Lucide icon name, e.g. `Gift`. */
  icon?: string;
  /**
   * Singleton settings rows (issue #180) set `true` and link to
   * `/app/settings/{entity}`; the shell renders them in its Settings
   * area instead of under the app's regular navigation.
   */
  singleton?: boolean;
}

/**
 * A frontend module definition, created with {@link defineFrontendModule}.
 * See ARCHITECTURE.md §17.4 for the full shape.
 */
export interface FrontendModule {
  /** Module name, matching `module.yaml` (e.g. `loyalty`). */
  name: string;
  /** Widget overrides keyed by `entity.field`, e.g. `test.Customer.loyalty_tier`. */
  widgets?: Record<string, WidgetComponent>;
  /** Contributions keyed by slot name; {@link STANDARD_SLOT_NAMES} lists every place there is. */
  slots?: Record<string, SlotComponent | SlotComponent[]>;
  /** Pages contributed by the module. Paths must be unique. */
  routes?: FrontendRoute[];
  /** Navigation entries. Paths must be unique. */
  navigation?: FrontendNavigationEntry[];
}

/**
 * Declare a frontend module. The returned object is registered with the
 * {@link FrontendRegistry} by the generated module list (ARCHITECTURE.md
 * §17.5); validation of slot names and duplicate keys happens there, where
 * every installed module is visible.
 */
export function defineFrontendModule(mod: FrontendModule): FrontendModule {
  return mod;
}
