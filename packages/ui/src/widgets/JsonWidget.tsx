import { type WidgetProps, needsValue } from "@justerp/engine";
import { type JSX, useEffect, useState } from "react";
import { Textarea } from "../components/ui/textarea.js";
import { FieldShell, errorClass, isLocked } from "./field.js";

function stringify(value: unknown): string {
  if (value === null || value === undefined) return "";
  if (typeof value === "string") return value;
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    // eslint-disable-next-line @typescript-eslint/no-base-to-string -- the value is a JSON scalar at runtime; String() is the intended conversion
    return String(value);
  }
}

/**
 * Code-style editor for `json` fields. Text edits validate as JSON: valid
 * input propagates the parsed value, invalid input shows an inline error and
 * keeps the previous value. Blur reformats valid JSON for readability.
 */
export function JsonWidget(props: WidgetProps): JSX.Element {
  const { def, value, onChange, error } = props;
  const locked = isLocked(def, props);
  const [text, setText] = useState(() => stringify(value));
  const [invalid, setInvalid] = useState(false);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- pre-existing state sync from loaded data; deriving it during render changes when the draft resets
    setText(stringify(value));
    setInvalid(false);
  }, [value]);

  const apply = (next: string): void => {
    setText(next);
    if (next.trim().length === 0) {
      setInvalid(false);
      onChange(null);
      return;
    }
    try {
      onChange(JSON.parse(next) as unknown);
      setInvalid(false);
    } catch {
      setInvalid(true);
    }
  };

  const shownError = invalid ? "Invalid JSON: check quotes, commas and brackets." : error;

  return (
    <FieldShell def={def} error={shownError}>
      {(controlId, describedBy) =>
        locked ? (
          <output
            id={controlId}
            aria-describedby={describedBy}
            className="block min-h-8 w-full overflow-auto rounded-md border border-input bg-card p-2 font-mono text-sm whitespace-pre-wrap text-foreground"
          >
            {text.length > 0 ? text : "—"}
          </output>
        ) : (
          <Textarea
            id={controlId}
            className={errorClass(shownError)}
            value={text}
            rows={6}
            spellCheck={false}
            placeholder={def.options?.placeholder ?? '{"key": "value"}'}
            required={needsValue(def)}
            aria-required={needsValue(def)}
            aria-invalid={shownError !== undefined}
            aria-describedby={describedBy}
            disabled={props.disabled}
            onChange={(event) => apply(event.target.value)}
            onBlur={() => {
              try {
                const parsed: unknown = JSON.parse(text) as unknown;
                setText(JSON.stringify(parsed, null, 2));
              } catch {
                // Keep the text as typed so the user can fix it.
              }
            }}
          />
        )
      }
    </FieldShell>
  );
}
