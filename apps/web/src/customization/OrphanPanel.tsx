import { useI18n } from "@justerp/engine";
import { Button, Input, Label } from "@justerp/ui";
import { useState, type JSX } from "react";
import { Link } from "react-router-dom";
import {
  useDiscardCustomization,
  useOrphans,
  useRepointCustomization,
} from "../engine/customizations.js";
import { useEntityMeta } from "../engine/metadata.js";

/**
 * Orphaned-customization warnings (issue #41): patches whose target
 * disappeared after a module upgrade. A tenant admin can discard them or
 * re-point them at a live target.
 */
export function OrphanPanel({ entity }: { entity: string }): JSX.Element {
  const { t } = useI18n();
  const { data: orphans = [], isLoading, isError } = useOrphans(entity);
  const metaQuery = useEntityMeta(entity);
  const discard = useDiscardCustomization(entity);
  const repoint = useRepointCustomization(entity);
  const [targets, setTargets] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);

  if (isLoading) {
    return <p className="text-sm text-muted-foreground">{t("custom.orphans.checking")}</p>;
  }
  if (isError) {
    return (
      <p role="alert" className="text-sm text-destructive">
        {t("custom.orphans.load_failed")}
      </p>
    );
  }
  const offers = metaQuery.data?.data.workflow_offers ?? [];
  const offerNote = offers.length > 0 && (
    <p role="note" className="text-sm">
      {t("workflow.offers.message", {
        steps: offers.map((step) => `${step.name}: ${step.from} → ${step.to}`).join(", "),
      })}{" "}
      <Link to={`/app/admin/workflows/${encodeURIComponent(entity)}`} className="underline">
        {t("workflow.invalid.open_designer")}
      </Link>
    </p>
  );
  if (orphans.length === 0) {
    return (
      <div className="flex flex-col gap-3">
        {offerNote}
        <p className="text-sm text-muted-foreground">{t("custom.orphans.empty")}</p>
      </div>
    );
  }

  // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
  const liveTargets = Object.keys(metaQuery.data?.data?.views ?? {});
  const onError = (e: unknown): void =>
    setError(e instanceof Error ? e.message : "Request failed.");

  return (
    <div className="flex flex-col gap-3">
      {offerNote}
      <p className="text-sm text-muted-foreground">
        {t("custom.orphans.intro", { count: orphans.length })}
      </p>
      {error !== null && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
      <ul className="flex flex-col gap-3" aria-label={t("custom.orphans.list_label")}>
        {orphans.map((item) => (
          <li
            key={item.id}
            className="flex flex-col gap-2 rounded-md border border-destructive/40 bg-card p-3"
          >
            <p className="text-sm font-semibold">
              {item.kind} <code className="font-normal text-muted-foreground">{item.target}</code>
            </p>
            {item.orphan_reason !== null && (
              <p className="text-xs text-muted-foreground">{item.orphan_reason}</p>
            )}
            {item.kind === "workflow" ? (
              // Discarding it would take the approvals away: it is fixed in the designer.
              <Link
                to={`/app/admin/workflows/${encodeURIComponent(entity)}`}
                className="text-sm underline"
              >
                {t("workflow.invalid.open_designer")}
              </Link>
            ) : (
              <>
                <div className="flex flex-col gap-1">
                  <Label htmlFor={`repoint-${item.id}`}>{t("custom.orphans.repoint_label")}</Label>
                  <div className="flex gap-2">
                    <Input
                      id={`repoint-${item.id}`}
                      className="min-h-11"
                      list={`live-targets-${item.id}`}
                      defaultValue={targets[item.id] ?? item.target}
                      disabled={discard.isPending || repoint.isPending}
                      onChange={(event) =>
                        setTargets((prev) => ({ ...prev, [item.id]: event.target.value }))
                      }
                    />
                    <datalist id={`live-targets-${item.id}`}>
                      {liveTargets.map((key) => (
                        <option key={key} value={key} />
                      ))}
                    </datalist>
                    <Button
                      type="button"
                      size="sm"
                      className="min-h-11 shrink-0"
                      disabled={discard.isPending || repoint.isPending}
                      aria-label={t("custom.orphans.repoint_action", {
                        kind: item.kind,
                        target: item.target,
                      })}
                      onClick={() =>
                        repoint.mutate(
                          { id: item.id, payload: { target: targets[item.id] ?? item.target } },
                          { onError },
                        )
                      }
                    >
                      {t("custom.orphans.repoint")}
                    </Button>
                  </div>
                </div>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  className="min-h-11 self-start"
                  disabled={discard.isPending || repoint.isPending}
                  aria-label={t("custom.orphans.discard_action", {
                    kind: item.kind,
                    target: item.target,
                  })}
                  onClick={() => discard.mutate(item.id, { onError })}
                >
                  {t("custom.orphans.discard")}
                </Button>
              </>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}
