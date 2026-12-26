import { useI18n } from "@justerp/engine";
import type { JSX } from "react";
import { Link } from "react-router-dom";
import { useEntityMeta } from "../engine/metadata.js";

/**
 * What an administrator must know about the tenant's own approval workflow
 * (issue #424): that it blocks the documents, or that the module offers steps
 * it lacks. Renders nothing when there is nothing to say.
 */
export function WorkflowNotice({ entity }: { entity: string }): JSX.Element | null {
  const { t } = useI18n();
  const meta = useEntityMeta(entity).data?.data;
  const problem = meta?.workflow_problem ?? null;
  const offers = meta?.workflow_offers ?? [];
  if (meta === undefined || (problem === null && offers.length === 0)) return null;
  return (
    <section aria-label={t("custom.dialog.workflow_title")} className="flex flex-col gap-2 text-sm">
      <h3 className="font-semibold">{t("custom.dialog.workflow_title")}</h3>
      {problem !== null ? (
        // The designer lists the offered steps too, after the problem.
        <div role="alert" className="text-destructive">
          <p className="font-medium">{t("workflow.invalid.title", { entity: meta.label })}</p>
          <p>{t("workflow.invalid.fix", { problem })}</p>
        </div>
      ) : (
        <p role="note">
          {t("workflow.offers.message", {
            steps: offers.map((step) => `${step.name}: ${step.from} → ${step.to}`).join(", "),
          })}
        </p>
      )}
      <Link
        to={`/app/admin/workflows/${encodeURIComponent(entity)}`}
        className="self-start underline"
      >
        {t("workflow.invalid.open_designer")}
      </Link>
    </section>
  );
}
