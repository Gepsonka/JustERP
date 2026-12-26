import { X } from "lucide-react";
import type { JSX } from "react";
import { Button } from "../components/ui/button.js";
import { useUiText } from "../text.js";

/** Empties the field beside it. Shown only while there is something to empty. */
export function ClearButton(props: {
  /** Name of the field. */
  label: string;
  onClear: () => void;
  tabIndex?: number;
}): JSX.Element {
  const { t } = useUiText();
  return (
    <Button
      type="button"
      variant="ghost"
      size="icon"
      tabIndex={props.tabIndex}
      aria-label={t("ui.link.clear", { label: props.label })}
      onClick={props.onClear}
    >
      <X className="size-4" aria-hidden="true" />
    </Button>
  );
}
