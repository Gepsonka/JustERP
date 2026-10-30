import type { JSX } from "react";
import { useEffect, useId, useRef, useState } from "react";
import type { WidgetProps } from "@justerp/engine";
import { fieldLabel } from "@justerp/engine";
import { cn } from "../cn.js";
import { FieldShell, controlClasses, isLocked } from "./field.js";

/** One searchable target of a `link` field. */
export interface LinkOption {
  id: string;
  label: string;
}

/** Extra props the renderer may pass; all optional so registry use still works. */
export interface LinkWidgetExtra {
  /** Search the target entity. Defaults to filtering `initialOptions`. */
  onSearch?: (query: string, signal: AbortSignal) => Promise<LinkOption[]>;
  /** Options shown before the user types. */
  initialOptions?: LinkOption[];
  /** Debounce for search requests (ms). Defaults to 250. */
  searchDelay?: number;
  /** Placeholder for the search input. */
  searchPlaceholder?: string;
}

function labelFor(id: string, options: LinkOption[]): string {
  return options.find((option) => option.id === id)?.label ?? id;
}

/** Props for the shell-free combobox, shared by `link` and `dynamic_link`. */
export interface LinkComboboxProps {
  controlId: string;
  describedBy: string | undefined;
  fieldName: string;
  fieldLabel: string;
  required?: boolean;
  locked: boolean;
  readOnly?: boolean;
  disabled?: boolean;
  error: string | undefined;
  placeholder: string;
  value: unknown;
  onChange: (value: unknown) => void;
  extra: LinkWidgetExtra;
}

/**
 * Shell-free async combobox: text input filters the target entity through
 * `onSearch`, arrow keys move, Enter picks, Escape closes. Without
 * `onSearch` it filters `initialOptions` locally, so the widget works before
 * the API callback is wired.
 */
export function LinkCombobox(props: LinkComboboxProps): JSX.Element {
  const { value, onChange, extra } = props;
  const listId = useId();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [options, setOptions] = useState<LinkOption[]>(extra.initialOptions ?? []);
  const [active, setActive] = useState(0);
  const [pending, setPending] = useState(false);
  const abortRef = useRef<AbortController | null>(null);
  const selectedId = typeof value === "string" ? value : null;

  useEffect(() => {
    setOptions(extra.initialOptions ?? []);
  }, [extra.initialOptions]);

  useEffect(() => {
    const delay = extra.searchDelay ?? 250;
    const onSearch = extra.onSearch;
    if (onSearch === undefined) {
      const base = extra.initialOptions ?? [];
      const needle = query.trim().toLowerCase();
      setOptions(
        needle.length === 0 ? base : base.filter((o) => o.label.toLowerCase().includes(needle)),
      );
      setActive(0);
      return;
    }
    const timer = setTimeout(() => {
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;
      setPending(true);
      onSearch(query, controller.signal)
        .then((found) => {
          if (!controller.signal.aborted) {
            setOptions(found);
            setActive(0);
          }
        })
        .catch(() => {
          // Aborted or failed searches keep the previous options.
        })
        .finally(() => {
          if (!controller.signal.aborted) setPending(false);
        });
    }, delay);
    return () => {
      clearTimeout(timer);
    };
  }, [query, extra]);

  useEffect(() => {
    return () => {
      abortRef.current?.abort();
    };
  }, []);

  const pick = (option: LinkOption): void => {
    onChange(option.id);
    setOpen(false);
    setQuery("");
  };

  return (
    <div className="relative w-full">
      <div className="flex w-full items-center gap-1">
        <input
          id={props.controlId}
          type="text"
          role="combobox"
          aria-expanded={open}
          aria-controls={listId}
          aria-autocomplete="list"
          aria-label={props.fieldLabel}
          aria-invalid={props.error !== undefined}
          aria-describedby={props.describedBy}
          className={controlClasses(props.error)}
          value={open ? query : selectedId === null ? "" : labelFor(selectedId, options)}
          placeholder={props.placeholder}
          required={props.required}
          aria-required={props.required}
          disabled={props.locked || props.disabled}
          readOnly={props.readOnly}
          onFocus={() => setOpen(true)}
          onChange={(event) => {
            setQuery(event.target.value);
            setOpen(true);
          }}
          onKeyDown={(event) => {
            if (event.key === "ArrowDown") {
              event.preventDefault();
              setOpen(true);
              setActive((index) => Math.min(index + 1, Math.max(options.length - 1, 0)));
            } else if (event.key === "ArrowUp") {
              event.preventDefault();
              setActive((index) => Math.max(index - 1, 0));
            } else if (event.key === "Enter") {
              const option = options[active];
              if (open && option !== undefined) {
                event.preventDefault();
                pick(option);
              }
            } else if (event.key === "Escape") {
              setOpen(false);
            }
          }}
          onBlur={() => {
            // Close after the click on an option lands.
            setTimeout(() => setOpen(false), 100);
          }}
        />
        {selectedId !== null && !props.locked ? (
          <button
            type="button"
            aria-label={`Clear ${props.fieldLabel}`}
            className="h-8 shrink-0 rounded-md border border-input bg-card px-2 text-sm text-muted-foreground"
            onClick={() => {
              onChange(null);
              setQuery("");
            }}
          >
            ✕
          </button>
        ) : null}
      </div>
      {pending ? (
        <p className="mt-1 text-sm text-muted-foreground" role="status">
          Searching…
        </p>
      ) : null}
      {open && !props.locked ? (
        <ul
          id={listId}
          role="listbox"
          aria-label={props.fieldLabel}
          className="absolute z-10 mt-1 max-h-48 w-full overflow-auto rounded-md border border-border bg-popover text-popover-foreground shadow-md"
        >
          {options.length === 0 ? (
            <li className="px-2 py-1 text-sm text-muted-foreground">No matches</li>
          ) : (
            options.map((option, index) => (
              <li
                key={option.id}
                id={`${listId}-${index}`}
                role="option"
                aria-selected={option.id === selectedId || index === active}
                className={cn(
                  "cursor-pointer px-2 py-1 text-sm",
                  index === active ? "bg-accent text-accent-foreground" : null,
                )}
                onMouseDown={(event) => {
                  event.preventDefault();
                  pick(option);
                }}
                onMouseEnter={() => setActive(index)}
              >
                {option.label}
              </li>
            ))
          )}
        </ul>
      ) : null}
    </div>
  );
}

/**
 * Async combobox for `link` fields. The target entity comes from
 * `options.target`; searching is injected through `onSearch`.
 */
export function LinkWidget(props: WidgetProps & LinkWidgetExtra): JSX.Element {
  const { def, value, onChange, error } = props;
  const locked = isLocked(def, props);
  const placeholder =
    props.searchPlaceholder ??
    (def.options?.placeholder !== undefined ? String(def.options.placeholder) : "Search…");
  return (
    <FieldShell def={def} error={error}>
      {(controlId, describedBy) => (
        <LinkCombobox
          controlId={controlId}
          describedBy={describedBy}
          fieldName={def.name}
          fieldLabel={fieldLabel(def)}
          required={def.required}
          locked={locked}
          readOnly={props.readOnly}
          disabled={props.disabled}
          error={error}
          placeholder={placeholder}
          value={value}
          onChange={onChange}
          extra={props}
        />
      )}
    </FieldShell>
  );
}
