import { formatList, useI18n, type ServiceAccount } from "@justerp/engine";
import { TriangleAlert } from "lucide-react";
import type { JSX, ReactNode } from "react";

/** Whether the people behind it keep an account or a secret from something it should do. */
export function isHeldBack({ not_in_effect }: Pick<ServiceAccount, "not_in_effect">): boolean {
  return Object.keys(not_in_effect).length > 0;
}

/** The actions and field levels of a scope in words. */
export function useActionNames(): (actions: string[]) => string {
  const { t, language } = useI18n();
  return (actions) =>
    formatList(
      actions.map((action) =>
        action.startsWith("level ")
          ? t("access.service_accounts.field_level", { level: action.slice("level ".length) })
          : t(`access.service_accounts.action_${action}`),
      ),
      language,
    );
}

/** A warning about scopes that don't work now: why, which, and what to do (`children`). */
export function NotInEffect({
  reason,
  missing,
  labelOf,
  children,
}: {
  reason: string;
  /** Per record type; leave it out where nothing works at all. */
  missing?: Record<string, string[]>;
  labelOf: (entity: string) => string;
  children?: ReactNode;
}): JSX.Element {
  const named = useActionNames();
  return (
    <div className="flex gap-2 rounded-md border border-warning/50 p-2 text-sm">
      <TriangleAlert className="mt-0.5 size-4 shrink-0 text-warning" aria-hidden="true" />
      <div className="flex min-w-0 flex-col items-start gap-2">
        <p>{reason}</p>
        {missing !== undefined && (
          <ul>
            {Object.entries(missing).map(([entity, actions]) => (
              <li key={entity}>
                {labelOf(entity)}: {named(actions)}
              </li>
            ))}
          </ul>
        )}
        {children}
      </div>
    </div>
  );
}
