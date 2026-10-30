import type { JSX, ReactNode } from "react";
import { useId } from "react";
import { CircleAlert } from "lucide-react";
import type { WidgetProps } from "@justerp/engine";
import { fieldLabel } from "@justerp/engine";
import { cn } from "../cn.js";
import { Label } from "../components/ui/label.js";

export type { WidgetProps };

/** 36px control shared by every widget (matches the Input contract). */
export const CONTROL_CLASSES =
  "h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm text-foreground tabular-nums";

/** Error state: the destructive border replaces the input border. */
export const ERROR_CONTROL_CLASSES = "border-destructive";

export interface FieldShellProps {
  def: WidgetProps["def"];
  error?: string;
  children: (controlId: string, describedBy: string | undefined) => ReactNode;
}

/**
 * Label, required asterisk, control, help text and error message wiring
 * shared by every default widget. The label is always tied to the control id;
 * errors use `role="alert"` so they are announced.
 */
export function FieldShell({ def, error, children }: FieldShellProps): JSX.Element {
  const controlId = useId();
  const helpId = useId();
  const errorId = useId();
  const describedBy = [def.options?.help !== undefined ? helpId : null, error ? errorId : null]
    .filter((id): id is string => id !== null)
    .join(" ");
  const label = fieldLabel(def);

  return (
    <div className="flex w-full flex-col gap-1">
      <Label
        htmlFor={controlId}
        className="text-[13px] font-medium text-muted-foreground"
      >
        {label}
        {def.required === true ? (
          <span className="text-destructive" aria-hidden="true">
            {" *"}
          </span>
        ) : null}
      </Label>
      {children(controlId, describedBy.length > 0 ? describedBy : undefined)}
      {def.options?.help !== undefined && typeof def.options.help === "string" ? (
        <p id={helpId} className="text-sm text-muted-foreground">
          {def.options.help}
        </p>
      ) : null}
      {error !== undefined && error.length > 0 ? (
        <p id={errorId} role="alert" className="flex items-center gap-1 text-sm text-destructive">
          <CircleAlert className="size-4 shrink-0" aria-hidden="true" />
          {error}
        </p>
      ) : null}
    </div>
  );
}

/** Error-state tail classes for primitives (border + ring turn destructive). */
export function errorClass(error?: string): string | undefined {
  return error ? "border-destructive focus-visible:ring-destructive" : undefined;
}

/** Merge the shared control classes with an error border when needed. */
export function controlClasses(error?: string, extra?: string): string {
  return cn(CONTROL_CLASSES, error ? ERROR_CONTROL_CLASSES : null, extra);
}

/** Props passed to a labelled control rendered inside {@link FieldShell}. */
export interface ShellControlProps {
  controlId: string;
  describedBy: string | undefined;
  invalid: boolean;
}

/** True when the widget must not accept edits (doc-level or field-level). */
export function isLocked(
  def: WidgetProps["def"],
  props: Pick<WidgetProps, "readOnly" | "disabled">,
): boolean {
  return props.readOnly === true || props.disabled === true || def.read_only === true;
}

/** Read a string option without ever touching `any`. */
export function stringOption(def: WidgetProps["def"], key: string): string | undefined {
  const raw = def.options?.[key];
  return typeof raw === "string" ? raw : undefined;
}
