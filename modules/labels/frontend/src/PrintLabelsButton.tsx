/**
 * "Print labels" on every document and every list. It shows only where a
 * label exists for the entity, the person may print it and files can be
 * stored; no module has to know about labels.
 */
import { useFeature, useI18n, type RecordActionSlotProps, type SlotProps } from "@justerp/engine";
import { Button } from "@justerp/ui";
import { useQuery } from "@tanstack/react-query";
import { Tag } from "lucide-react";
import { useRef, useState, type JSX } from "react";
import { labelKeys, listTemplates, type PrintSource } from "./labelsApi.js";
import { PrintLabelsDialog } from "./PrintLabelsDialog.js";

export function PrintLabelsFormAction(props: RecordActionSlotProps): JSX.Element | null {
  if (typeof props.entity !== "string" || typeof props.documentId !== "string") return null;
  return <PrintLabelsButton entity={props.entity} source={{ documentIds: [props.documentId] }} />;
}

export interface PrintLabelsToolbarProps extends SlotProps {
  entity?: unknown;
  /** The list's filters and order: the labels follow what is on screen. */
  filters?: unknown;
  orderBy?: unknown;
}

export function PrintLabelsToolbar(props: PrintLabelsToolbarProps): JSX.Element | null {
  if (typeof props.entity !== "string") return null;
  const { filters, orderBy } = props;
  const source: PrintSource = {
    ...(typeof filters === "object" && filters !== null && !Array.isArray(filters)
      ? { filters: filters as Record<string, unknown> }
      : {}),
    ...(typeof orderBy === "string" && orderBy !== "" ? { orderBy } : {}),
  };
  return <PrintLabelsButton entity={props.entity} source={source} />;
}

function PrintLabelsButton({
  entity,
  source,
}: {
  entity: string;
  source: PrintSource;
}): JSX.Element | null {
  const { t } = useI18n();
  const feature = useFeature("labels.print");
  const [open, setOpen] = useState(false);
  const opener = useRef<HTMLButtonElement>(null);
  const templates = useQuery({
    queryKey: labelKeys.templates(entity),
    queryFn: () => listTemplates(entity),
    enabled: feature.available,
    staleTime: 60_000,
    retry: false,
  });
  const usable = (templates.data ?? []).filter((item) => !item.disabled && item.can_print);
  if (!feature.available || usable.length === 0) return null;
  return (
    <>
      <Button ref={opener} type="button" variant="outline" onClick={() => setOpen(true)}>
        <Tag className="size-4" aria-hidden="true" />
        {t("labels.print.title")}
      </Button>
      {open ? (
        <PrintLabelsDialog
          entity={entity}
          templates={usable}
          source={source}
          open={open}
          onOpenChange={setOpen}
          opener={opener}
        />
      ) : null}
    </>
  );
}
