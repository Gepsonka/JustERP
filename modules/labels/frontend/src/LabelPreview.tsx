/** A label as the server drew it, and what is wrong with it in words. */
import { useI18n } from "@justerp/engine";
import { CircleAlert, TriangleAlert } from "lucide-react";
import type { JSX } from "react";
import type { Issue, Preview } from "./labelsApi.js";

export function LabelPicture({ preview }: { preview: Preview }): JSX.Element {
  const { t } = useI18n();
  const size = t("labels.preview.size", {
    width: preview.width_mm,
    height: preview.height_mm,
  });
  return (
    <figure className="flex flex-col items-center gap-2">
      <img
        src={`data:image/png;base64,${preview.image}`}
        alt={t("labels.preview.alt", { size })}
        className="max-h-96 max-w-full rounded-sm border border-border"
      />
      <figcaption className="text-xs text-muted-foreground">{size}</figcaption>
    </figure>
  );
}

/** One problem as a sentence. */
export function useIssueText(): (issue: Issue) => string {
  const { t } = useI18n();
  return (issue) => t(`labels.issue.${issue.code}`, issue.params);
}

export function IssueLine({
  level,
  children,
}: {
  level: Issue["level"];
  children: React.ReactNode;
}): JSX.Element {
  const { t } = useI18n();
  const Symbol = level === "error" ? CircleAlert : TriangleAlert;
  return (
    <li className="flex items-start gap-2 text-sm">
      <Symbol
        className={`mt-0.5 size-4 shrink-0 ${level === "error" ? "text-destructive" : "text-warning-soft-foreground"}`}
        aria-label={t(`labels.issue.level.${level}`)}
      />
      <span className="min-w-0 break-words">{children}</span>
    </li>
  );
}

/** Names of fields that stay empty because the person may not read them. */
export function HiddenFields({ names }: { names: string[] }): JSX.Element | null {
  const { t } = useI18n();
  if (names.length === 0) return null;
  return (
    <p className="text-sm text-muted-foreground">
      {t("labels.preview.hidden", { fields: names.join(", ") })}
    </p>
  );
}
