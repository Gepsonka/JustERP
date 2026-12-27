import {
  type WidgetProps,
  fieldLabel,
  fromLocalInput,
  isSkipped,
  needsValue,
  offsetNote,
  parseMoment,
  timeZone,
  today,
  toLocalInput,
  useTimeZone,
  withOffsetNote,
} from "@justerp/engine";
import { CalendarIcon } from "lucide-react";
import { type FocusEvent, Fragment, type JSX, useId, useRef, useState } from "react";
import { cn } from "../cn.js";
import { Button } from "../components/ui/button.js";
import { Calendar } from "../components/ui/calendar.js";
import { Input } from "../components/ui/input.js";
import { Popover, PopoverContent, PopoverTrigger } from "../components/ui/popover.js";
import { type UiText, useUiText } from "../text.js";
import { ClearButton } from "./ClearButton.js";
import { FieldShell, errorClass, isLocked } from "./field.js";

function asText(value: unknown): string {
  return typeof value === "string" ? value : "";
}

/** Format an ISO date for read-only display in the caller's locale. */
export function formatDate(value: string, locale?: string): string {
  const parsed = new Date(`${value}T00:00:00`);
  if (Number.isNaN(parsed.getTime())) return value;
  return new Intl.DateTimeFormat(locale, {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(parsed);
}

/** A stored moment as text: the person's time, in the caller's locale. */
export function formatDateTime(value: string, locale?: string): string {
  const parsed = parseMoment(value);
  if (parsed === null) return value;
  const text = new Intl.DateTimeFormat(locale, {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    timeZone: timeZone(),
  }).format(parsed);
  return withOffsetNote(text, parsed);
}

/**
 * A date with a part missing is no value, and saving would empty the field:
 * the native input must not go on showing the rest of it.
 */
export function dropHalfDate(event: FocusEvent<HTMLInputElement>): void {
  if (event.target.validity.badInput) event.target.value = "";
}

interface DateTimeParts {
  type: "datetime-local" | "time";
  format: (value: string, locale?: string) => string;
  /** Smallest step in seconds; the browser hides the seconds without one. */
  step?: number;
}

/**
 * A formatted date that may go on in the next line after a separator, and not
 * within a number: `12/20/20` over `26` would read as another year.
 */
function BreakableDate({ text }: { text: string }): JSX.Element {
  const parts = text.split(/(?<=[/.-])/);
  return (
    <span className="min-w-0">
      {parts.map((part, index) => (
        // eslint-disable-next-line react/no-array-index-key -- the parts of one text have no other name
        <Fragment key={index}>
          {index > 0 && <wbr />}
          {part}
        </Fragment>
      ))}
    </span>
  );
}

/** Parse an ISO date (`YYYY-MM-DD`) into a local Date, or null when invalid. */
function parseIsoDate(text: string): Date | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(text);
  if (match === null) return null;
  const parsed = new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3]));
  return Number.isNaN(parsed.getTime()) ? null : parsed;
}

/** Format a Date back to ISO (`YYYY-MM-DD`) in local time. */
function toIsoDate(day: Date): string {
  const month = String(day.getMonth() + 1).padStart(2, "0");
  const date = String(day.getDate()).padStart(2, "0");
  return `${day.getFullYear()}-${month}-${date}`;
}

/**
 * `date` field default: a button trigger shows the locale-formatted date and
 * a popover holds a Calendar. The stored value stays ISO (`YYYY-MM-DD`).
 * Backspace or Delete on the closed box empties it, as in a link field.
 */
export function DateWidget(props: WidgetProps & { locale?: string }): JSX.Element {
  const { def, value, onChange, error } = props;
  const readonly = props.readOnly === true || def.read_only === true;
  const locked = isLocked(def, props);
  const text = asText(value);
  const selected = parseIsoDate(text);
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const clearable = text !== "" && !locked && !needsValue(def);
  return (
    <FieldShell def={def} error={error}>
      {(controlId, describedBy) =>
        locked && readonly ? (
          <output
            id={controlId}
            aria-describedby={describedBy}
            className="block min-h-9 text-sm text-foreground tabular-nums"
          >
            {text.length > 0 ? formatDate(text, props.locale) : "—"}
          </output>
        ) : (
          <div className="flex w-full flex-wrap items-center gap-1">
            <Popover open={open && !locked} onOpenChange={setOpen}>
              <PopoverTrigger asChild>
                <Button
                  ref={trigger}
                  id={controlId}
                  type="button"
                  variant="outline"
                  aria-required={needsValue(def)}
                  aria-invalid={error !== undefined}
                  aria-describedby={describedBy}
                  disabled={locked || props.disabled}
                  onKeyDown={(event) => {
                    if (!clearable || !["Backspace", "Delete"].includes(event.key)) return;
                    event.preventDefault();
                    onChange(null);
                  }}
                  className={cn(
                    "h-auto min-h-9 min-w-[min(100%,7rem)] flex-1 justify-start px-3 py-1 font-normal",
                    // As tall as the inputs beside it, also with large text.
                    "max-md:min-h-[max(2.25rem,44px)]",
                    // Large text in a narrow column: another line, not a wider page.
                    "whitespace-normal break-words text-start",
                    text.length === 0 && "text-muted-foreground",
                    errorClass(error),
                  )}
                >
                  <CalendarIcon className="size-4 shrink-0 opacity-50" aria-hidden="true" />
                  {text.length > 0 ? (
                    <BreakableDate text={formatDate(text, props.locale)} />
                  ) : (
                    <span className="min-w-0">{fieldLabel(def)}</span>
                  )}
                </Button>
              </PopoverTrigger>
              <PopoverContent className="w-auto p-0" align="start">
                <Calendar
                  mode="single"
                  // On the chosen day or today: arrows and Enter pick a date.
                  // eslint-disable-next-line jsx-a11y/no-autofocus -- the person just opened it
                  autoFocus
                  selected={selected ?? undefined}
                  today={parseIsoDate(today()) ?? undefined}
                  defaultMonth={selected ?? parseIsoDate(today()) ?? undefined}
                  onSelect={(day) => {
                    // Nothing comes for the day that is chosen already: it stays.
                    if (day !== undefined) onChange(toIsoDate(day));
                    setOpen(false);
                  }}
                />
              </PopoverContent>
            </Popover>
            {clearable ? (
              <ClearButton
                label={fieldLabel(def)}
                onClear={() => {
                  onChange(null);
                  // This button goes away with the value.
                  trigger.current?.focus();
                }}
              />
            ) : null}
          </div>
        )
      }
    </FieldShell>
  );
}

/**
 * Shared editor for `datetime` and `time`: native pickers for editing
 * (full keyboard support built in), locale-formatted text when locked.
 */
export function DateTimeBase(
  props: WidgetProps & {
    locale?: string;
    parts: DateTimeParts;
    onBlur?: () => void;
    /** What the person should know about the time they typed. */
    note?: string | null;
  },
): JSX.Element {
  const { def, value, onChange, error } = props;
  // Read-only fields show locale-formatted text; a merely disabled picker
  // stays a (non-interactive) native control like the other widgets.
  const readonly = props.readOnly === true || def.read_only === true;
  const locked = isLocked(def, props);
  const text = asText(value);
  const input = useRef<HTMLInputElement>(null);
  const noteId = useId();
  return (
    <FieldShell def={def} error={error}>
      {(controlId, describedBy) =>
        locked && readonly ? (
          <output
            id={controlId}
            aria-describedby={describedBy}
            className="block min-h-8 text-sm text-foreground tabular-nums"
          >
            {text.length > 0 ? props.parts.format(text, props.locale) : "—"}
          </output>
        ) : (
          <div className="flex w-full flex-wrap items-center gap-1">
            <Input
              ref={input}
              id={controlId}
              type={props.parts.type}
              step={props.parts.step}
              value={text}
              required={needsValue(def)}
              aria-required={needsValue(def)}
              aria-invalid={error !== undefined}
              aria-describedby={cn(describedBy, props.note != null && noteId) || undefined}
              disabled={props.disabled}
              className={cn("min-w-0 flex-1", errorClass(error))}
              onChange={(event) =>
                onChange(event.target.value.length > 0 ? event.target.value : null)
              }
              onBlur={(event) => {
                dropHalfDate(event);
                props.onBlur?.();
              }}
            />
            {text !== "" && !locked && !needsValue(def) ? (
              <ClearButton
                label={fieldLabel(def)}
                onClear={() => {
                  onChange(null);
                  input.current?.focus();
                }}
              />
            ) : null}
            {/* There before it has a text, or a screen reader would not say it. */}
            <p
              id={noteId}
              role="status"
              className="w-full break-words text-sm text-muted-foreground empty:hidden"
            >
              {props.note}
            </p>
          </div>
        )
      }
    </FieldShell>
  );
}

/** What the clock change on the day of a time does to it, if anything. */
function clockNote(t: UiText["t"], moment: Date, typed: string | undefined): string | null {
  const shown = toLocalInput(moment).slice(11);
  if (typed !== undefined && isSkipped(typed)) {
    return t("ui.datetime.skipped", { typed: typed.slice(11), time: shown });
  }
  const offset = offsetNote(moment);
  return offset === null ? null : t("ui.datetime.twice", { time: shown, offset });
}

/**
 * `datetime` field default. The value is the moment as the API stores it; the
 * input shows and takes the person's time. Only an edit writes a value back.
 *
 * What is typed stays until the field is left. On the day summer time starts
 * the "2" of 20:15 is a time that does not exist, and the value is an hour
 * later: in the box, that would change the time under the person's hands.
 * A note says which time is meant when the clocks change.
 */
export function DateTimeWidget(props: WidgetProps & { locale?: string }): JSX.Element {
  const { value, onChange } = props;
  const { t } = useUiText();
  const zone = useTimeZone();
  const moment = parseMoment(value);
  // They stay on screen once there were any, or they would vanish while typing.
  const [seconds, setSeconds] = useState(false);
  if (!seconds && moment !== null && moment.getSeconds() !== 0) setSeconds(true);
  const [typed, setTyped] = useState<{ text: string; value: unknown; zone: string } | null>(null);
  const [left, setLeft] = useState(false);
  // Unless the value was changed from outside meanwhile (discard, reload).
  const own = typed !== null && typed.value === value && typed.zone === zone ? typed : null;
  const asText = props.readOnly === true || props.def.read_only === true;
  return (
    <DateTimeBase
      {...props}
      value={
        moment === null || asText ? value : own !== null && !left ? own.text : toLocalInput(moment)
      }
      onChange={(text: unknown) => {
        const next = typeof text === "string" ? fromLocalInput(text, value) : null;
        setTyped(typeof text === "string" ? { text, value: next, zone } : null);
        setLeft(false);
        onChange(next);
      }}
      onBlur={() => setLeft(true)}
      note={moment === null ? null : clockNote(t, moment, own?.text)}
      parts={{ type: "datetime-local", format: formatDateTime, ...(seconds ? { step: 1 } : {}) }}
    />
  );
}

/** `time` field default (ISO `HH:MM`). */
export function TimeWidget(props: WidgetProps & { locale?: string }): JSX.Element {
  return <DateTimeBase {...props} parts={{ type: "time", format: (v) => v }} />;
}
