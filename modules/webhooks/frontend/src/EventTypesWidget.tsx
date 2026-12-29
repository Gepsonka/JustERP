import { fieldLabel, useI18n, type WidgetProps } from "@justerp/engine";
import { Checkbox, Label } from "@justerp/ui";
import { CircleAlert } from "lucide-react";
import { useEffect, useId, useState, type JSX } from "react";
import { KeyNotice, type KeyProblem } from "./KeyNotice.js";
import { fetchEventTypes } from "./webhookApi.js";

function asStringList(value: unknown): string[] {
  return Array.isArray(value)
    ? value.filter((item): item is string => typeof item === "string")
    : [];
}

/**
 * Event-type picker for `webhooks.WebhookSubscription.event_types`: checkbox
 * group over the live catalog (`GET /api/v1/webhooks/event-types`, which
 * reflects the event types the outbox really emits). Unknown stored values
 * are kept as extra checked rows so a rename never silently unsubscribes.
 */
export function EventTypesWidget(props: WidgetProps): JSX.Element {
  const { def, value, onChange, error } = props;
  const { t } = useI18n();
  const locked = props.readOnly === true || props.disabled === true || def.read_only === true;
  const selected = asStringList(value);
  const controlId = useId();
  const errorId = useId();
  const [options, setOptions] = useState<string[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [keyProblem, setKeyProblem] = useState<KeyProblem | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    fetchEventTypes(controller.signal)
      .then((loaded) => {
        setOptions(loaded.eventTypes);
        setKeyProblem(loaded.keyProblem);
        setLoadError(null);
      })
      .catch((caught: unknown) => {
        if (caught instanceof Error && caught.name === "AbortError") return;
        // Empty: no reason of its own, and the text is chosen where it is shown.
        setLoadError(caught instanceof Error ? caught.message : "");
      });
    return () => controller.abort();
  }, []);

  const toggle = (option: string, checked: boolean): void => {
    onChange(checked ? [...selected, option] : selected.filter((item) => item !== option));
  };

  const visible =
    options === null ? selected : [...options, ...selected.filter((s) => !options.includes(s))];
  const loadFailure =
    loadError === null ? undefined : loadError || t("webhooks.event_types.load_failed");
  const shownError = error ?? loadFailure;

  return (
    <div className="flex w-full flex-col gap-1">
      {/* This widget is the module's only part of the form for a new subscription. */}
      {keyProblem !== null && <KeyNotice problem={keyProblem} />}
      <Label htmlFor={controlId} className="text-[13px] font-medium text-muted-foreground">
        {fieldLabel(def)}
        {def.required === true ? (
          <span className="text-destructive" aria-hidden="true">
            {" *"}
          </span>
        ) : null}
      </Label>
      {/* eslint-disable-next-line jsx-a11y/role-supports-aria-props -- the checkbox group is the field control and announces its error state */}
      <div
        role="group"
        aria-labelledby={controlId}
        aria-invalid={shownError !== undefined}
        className="flex w-full flex-col gap-1 rounded-md border border-input bg-card px-2 py-1"
      >
        <span id={controlId} className="sr-only">
          {fieldLabel(def)}
        </span>
        {loadError !== null && options === null && selected.length === 0 ? (
          <p className="text-sm text-muted-foreground">{t("webhooks.event_types.unavailable")}</p>
        ) : (
          visible.map((option) => (
            <label key={option} className="flex items-center gap-2 text-sm text-foreground">
              <Checkbox
                checked={selected.includes(option)}
                disabled={locked}
                onCheckedChange={(next) => toggle(option, next === true)}
              />
              <code className="font-mono text-xs">{option}</code>
            </label>
          ))
        )}
      </div>
      {shownError !== undefined && shownError.length > 0 ? (
        <p id={errorId} role="alert" className="flex items-center gap-1 text-sm text-destructive">
          <CircleAlert className="size-4 shrink-0" aria-hidden="true" />
          {shownError}
        </p>
      ) : null}
    </div>
  );
}
