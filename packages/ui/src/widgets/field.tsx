import type { JSX, ReactNode } from "react";
import { useId } from "react";
import type { WidgetProps } from "@justerp/engine";
import { fieldLabel } from "@justerp/engine";
import { cn } from "../cn.js";

export type { WidgetProps };

/** 32px tall control shared by every widget (matches the Input contract). */
export const CONTROL_CLASSES =
  "h-8 w-full rounded-md border border-input bg-card px-2 text-sm text-foreground tabular-nums";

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
      <label htmlFor={controlId} className="text-sm font-medium text-foreground">
        {label}
        {def.required === true ? (
          <span className="text-destructive" aria-hidden="true">
            {" *"}
          </span>
        ) : null}
      </label>
      {children(controlId, describedBy.length > 0 ? describedBy : undefined)}
      {def.options?.help !== undefined && typeof def.options.help === "string" ? (
        <p id={helpId} className="text-sm text-muted-foreground">
          {def.options.help}
        </p>
      ) : null}
      {error !== undefined && error.length > 0 ? (
        <p id={errorId} role="alert" className="text-sm text-destructive">
          {error}
        </p>
      ) : null}
    </div>
  );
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
