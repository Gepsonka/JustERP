import { useI18n } from "@justerp/engine";
import { Button, Skeleton } from "@justerp/ui";
import { useQuery } from "@tanstack/react-query";
import { RefreshCw } from "lucide-react";
import type { JSX } from "react";
import { createPrintingClient } from "./printingApi.js";
import { printingKeys } from "./useFormatChoices.js";
import { refusalText } from "./usePrint.js";

export interface DocumentPreviewProps {
  formatId: string;
  entity: string;
  documentId: string;
}

/** The document in the chosen format, in a frame where no script runs. */
export function DocumentPreview({
  formatId,
  entity,
  documentId,
}: DocumentPreviewProps): JSX.Element {
  const { t } = useI18n();
  const preview = useQuery({
    queryKey: printingKeys.preview(formatId, documentId),
    queryFn: ({ signal }) =>
      createPrintingClient().previewFormat(formatId, { entity, document_id: documentId }, signal),
    // The document may change between two prints: always show it as it is now.
    gcTime: 0,
    retry: false,
    refetchOnWindowFocus: false,
  });
  if (preview.isFetching) {
    return (
      <div role="status">
        <span className="sr-only">{t("printing.jobs.preview_loading")}</span>
        <Skeleton className="h-[45vh] w-full" />
      </div>
    );
  }
  if (preview.error !== null) {
    return (
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-border p-3">
        <p role="alert" className="min-w-0 break-words text-sm text-destructive">
          {t("printing.jobs.preview_failed", { problem: refusalText(preview.error, t) })}
        </p>
        <Button type="button" variant="outline" size="sm" onClick={() => void preview.refetch()}>
          <RefreshCw aria-hidden="true" />
          {t("printing.jobs.preview_again")}
        </Button>
      </div>
    );
  }
  return (
    <iframe
      title={t("printing.jobs.preview")}
      sandbox=""
      srcDoc={preview.data?.html}
      // Paper is white in a dark theme too.
      className="h-[45vh] w-full rounded-md border border-border bg-white"
    />
  );
}
