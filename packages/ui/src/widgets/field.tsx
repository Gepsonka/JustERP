import { type WidgetProps, fieldLabel, needsValue } from "@justerp/engine";
import { CircleAlert } from "lucide-react";
import { type JSX, type ReactNode, createContext, useContext, useId } from "react";
import { cn } from "../cn.js";
import { Label } from "../components/ui/label.js";

/**
 * Lets a section hide a redundant field label: when a section holds a
 * single field whose label repeats the section title ("Notes" / "Notes"),
 * the section wraps that field in {@link HideFieldLabels} and the label
 * renders visually hidden but still associated with the control. Context
 * (not a `WidgetProps` field) so the widget registry contract is untouched
 * and custom widgets keep working unchanged.
 */
const HiddenFieldLabelContext = createContext(false);

export function HideFieldLabels({ children }: { children: ReactNode }): JSX.Element {
  return <HiddenFieldLabelContext.Provider value>{children}</HiddenFieldLabelContext.Provider>;
}

/** Labels back on, for fields nested inside one whose own label is hidden. */
export function ShowFieldLabels({ children }: { children: ReactNode }): JSX.Element {
  return (
    <HiddenFieldLabelContext.Provider value={false}>{children}</HiddenFieldLabelContext.Provider>
  );
}

export type { WidgetProps };

/** Plain text: it keeps its line breaks, and a long word never widens the page. */
export const HELP_CLASSES = "whitespace-pre-line [overflow-wrap:anywhere]";

/** The help text of a field, a module's (`options.help`) or a tenant's own. */
export function helpText(def: WidgetProps["def"]): string | undefined {
  const help = def.options?.help;
  return typeof help === "string" && help !== "" ? help : undefined;
}

/** 36px control shared by every widget (matches the Input contract). */
export const CONTROL_CLASSES =
  "h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm text-foreground tabular-nums max-md:min-h-[44px] max-md:text-base";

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
  const hideLabel = useContext(HiddenFieldLabelContext);
  const helpId = useId();
  const errorId = useId();
  const help = helpText(def);
  const describedBy = [help !== undefined ? helpId : null, error ? errorId : null]
    .filter((id): id is string => id !== null)
    .join(" ");
  const label = fieldLabel(def);

  return (
    <div className="flex w-full flex-col gap-1">
      <Label
        htmlFor={controlId}
        className={cn(
          "text-[13px] font-medium text-muted-foreground",
          // Visually hidden but still associated: screen readers announce it.
          hideLabel && "sr-only",
        )}
      >
        {label}
        {needsValue(def) ? (
          <span className="text-destructive" aria-hidden="true">
            {" *"}
          </span>
        ) : null}
      </Label>
      {children(controlId, describedBy.length > 0 ? describedBy : undefined)}
      {help !== undefined ? (
        <p id={helpId} className={cn("text-sm text-muted-foreground", HELP_CLASSES)}>
          {help}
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

/** Tells a control that only shows its value from one to type into. */
export const READ_ONLY_CLASSES = "bg-muted shadow-none";

/** The same for a checkbox. */
export const READ_ONLY_BOX_CLASSES =
  "cursor-default border-muted-foreground shadow-none data-[state=checked]:bg-muted-foreground data-[state=checked]:text-background";

/** The value may be read, but not changed: by the state of the document or by the field. */
export function isReadOnly(def: WidgetProps["def"], props: Pick<WidgetProps, "readOnly">): boolean {
  return props.readOnly === true || def.read_only === true;
}

/** True when the widget must not accept edits, also only for the time of a save. */
export function isLocked(
  def: WidgetProps["def"],
  props: Pick<WidgetProps, "readOnly" | "disabled">,
): boolean {
  return isReadOnly(def, props) || props.disabled === true;
}

/** Read a string option without ever touching `any`. */
export function stringOption(def: WidgetProps["def"], key: string): string | undefined {
  const raw = def.options?.[key];
  return typeof raw === "string" ? raw : undefined;
}
