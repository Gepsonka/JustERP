import { useI18n } from "@justerp/engine";
import type { JSX } from "react";

/** The entities made in the app, which an export or a run does not reach yet. */
export function EntitiesLeftOut({ entities }: { entities: unknown }): JSX.Element | null {
  const { t } = useI18n();
  if (!Array.isArray(entities) || entities.length === 0) return null;
  return (
    <span className="mt-2 block font-medium text-foreground">
      {t("compliance.entities_left_out", { entities: entities.join(", ") })}
    </span>
  );
}
