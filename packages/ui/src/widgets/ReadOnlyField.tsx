import type { JSX } from "react";
import { cn } from "../cn.js";
import { Input } from "../components/ui/input.js";
import { Textarea } from "../components/ui/textarea.js";
import { READ_ONLY_CLASSES } from "./field.js";

export interface ReadOnlyFieldProps {
  id: string | undefined;
  describedBy: string | undefined;
  /** What the person reads; empty when there is no value. */
  text: string;
  invalid?: boolean;
  /** Text over several lines, with this many of them in sight. */
  rows?: number;
  className?: string;
}

/**
 * A value that this person may read but not change, in place of a picker: it
 * is reached with Tab, selected and copied like any text, and never dimmed.
 */
export function ReadOnlyField({
  id,
  describedBy,
  text,
  invalid = false,
  rows,
  className,
}: ReadOnlyFieldProps): JSX.Element {
  const shared = {
    id,
    readOnly: true,
    value: text,
    placeholder: "—",
    "aria-invalid": invalid,
    "aria-describedby": describedBy,
    className: cn(READ_ONLY_CLASSES, className),
  };
  return rows === undefined ? (
    <Input type="text" {...shared} />
  ) : (
    <Textarea rows={rows} spellCheck={false} {...shared} />
  );
}
