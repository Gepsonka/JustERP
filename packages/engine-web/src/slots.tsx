import { useSyncExternalStore, type JSX } from "react";
import type { SlotProps, WidgetComponent } from "./define-module.js";
import { ModuleTexts } from "./i18n/provider.js";
import { type FrontendRegistry, type SlotEntry, frontendRegistry } from "./registry.js";

/** Props of the `<Slot>` outlet: the slot name plus props forwarded to each contribution. */
export interface SlotOutletProps extends SlotProps {
  /** Standard slot name, e.g. `test.Customer.form.footer`. */
  name: string;
  /** Registry to read from. Defaults to the process-wide {@link frontendRegistry}. */
  registry?: FrontendRegistry;
}

/**
 * Render every component registered for a named slot (ARCHITECTURE.md §17.4),
 * in module registration order. Renders nothing when no enabled module
 * contributes to the slot. Contributions re-render when the registry changes,
 * and each appears once its module's texts are there.
 */
export function Slot({
  name,
  registry = frontendRegistry,
  ...props
}: SlotOutletProps): JSX.Element {
  const entries = useSlotComponents(name, registry);
  // eslint-disable-next-line react/jsx-no-useless-fragment -- an empty element keeps the JSX.Element return type
  if (entries.length === 0) return <></>;
  return (
    <>
      {entries.map(({ module, component: Component }) => (
        <ModuleTexts key={module} module={module}>
          <Component {...props} />
        </ModuleTexts>
      ))}
    </>
  );
}

/**
 * List the components registered for a slot, re-read when the registry
 * changes (module registered, enabled modules changed).
 */
export function useSlotComponents(
  name: string,
  registry: FrontendRegistry = frontendRegistry,
): SlotEntry[] {
  useSyncExternalStore(registry.subscribe, registry.getVersion);
  return registry.getSlot(name);
}

/**
 * Resolve the widget for a field: the `entity.field` override first, then
 * the field type default (ARCHITECTURE.md §17.2). Returns `undefined` when
 * neither is registered. Re-resolves when the registry changes.
 */
export function useWidget(
  entity: string,
  field: string,
  fieldType: string,
  registry: FrontendRegistry = frontendRegistry,
): WidgetComponent | undefined {
  useSyncExternalStore(registry.subscribe, registry.getVersion);
  return registry.resolveWidget(entity, field, fieldType);
}
