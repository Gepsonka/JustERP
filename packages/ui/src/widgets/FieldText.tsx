import type { FieldDef } from "@justerp/engine";
import type { JSX } from "react";
import { useUiText } from "../text.js";
import { formatFieldValue } from "./field-display.js";
import { useLinkLabel } from "./link-labels.js";
import type { LinkWidgetExtra } from "./LinkWidget.js";

export interface FieldTextProps {
  def: FieldDef;
  value: unknown;
  /** Shown when there is no value. */
  empty?: string;
  locale?: string;
  /** Currency of the document, for amounts whose field names none. */
  currency?: string;
  /** Finds the title behind the id of a link. */
  loadLabel?: LinkWidgetExtra["loadLabel"];
}

/** A field value as text, not as a control: a linked record by its title, amounts formatted. */
export function FieldText({
  def,
  value,
  empty = "",
  locale,
  currency,
  loadLabel,
}: FieldTextProps): JSX.Element {
  const { t } = useUiText();
  if (def.type === "link" && typeof value === "string" && value !== "") {
    return <LinkText id={value} loadLabel={loadLabel} />;
  }
  const text = formatFieldValue(def, value, {
    yes: t("ui.value.yes"),
    no: t("ui.value.no"),
    ...(locale === undefined ? {} : { locale }),
    ...(currency === undefined ? {} : { currency }),
  });
  return <>{text === "" ? empty : text}</>;
}

function LinkText({
  id,
  loadLabel,
}: {
  id: string;
  loadLabel: LinkWidgetExtra["loadLabel"];
}): JSX.Element {
  return <>{useLinkLabel(id, loadLabel)}</>;
}
