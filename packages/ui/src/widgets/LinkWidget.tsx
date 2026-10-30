import type { JSX } from "react";
import { useEffect, useRef, useState } from "react";
import { Check, ChevronsUpDown, X } from "lucide-react";
import type { WidgetProps } from "@justerp/engine";
import { fieldLabel } from "@justerp/engine";
import { cn } from "../cn.js";
import { Button } from "../components/ui/button.js";
import {
  Command,
  CommandEmpty,
  CommandInput,
  CommandItem,
  CommandList,
} from "../components/ui/command.js";
import { Popover, PopoverContent, PopoverTrigger } from "../components/ui/popover.js";
import { FieldShell, errorClass, isLocked } from "./field.js";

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
 * Shell-free async combobox: a button trigger shows the selection and a
 * popover holds a Command list that searches the target entity through
 * `onSearch` (debounced). Arrow keys move, Enter picks, Escape closes.
 * Without `onSearch` the Command input filters `initialOptions` locally, so
 * the widget works before the API callback is wired.
 */
export function LinkCombobox(props: LinkComboboxProps): JSX.Element {
  const { value, onChange, extra } = props;
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [options, setOptions] = useState<LinkOption[]>(extra.initialOptions ?? []);
  const [pending, setPending] = useState(false);
  const abortRef = useRef<AbortController | null>(null);
  const selectedId = typeof value === "string" ? value : null;
  const selectedLabel =
    selectedId === null
      ? null
      : (options.find((option) => option.id === selectedId)?.label ?? selectedId);

  useEffect(() => {
    setOptions(extra.initialOptions ?? []);
  }, [extra.initialOptions]);

  useEffect(() => {
    const onSearch = extra.onSearch;
    if (onSearch === undefined) return;
    const delay = extra.searchDelay ?? 250;
    const timer = setTimeout(() => {
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;
      setPending(true);
      onSearch(query, controller.signal)
        .then((found) => {
          if (!controller.signal.aborted) setOptions(found);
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
    <div className="flex w-full items-center gap-1">
      <Popover open={open && !props.locked} onOpenChange={setOpen}>
        <PopoverTrigger asChild>
          <Button
            id={props.controlId}
            type="button"
            variant="outline"
            role="combobox"
            aria-expanded={open}
            aria-required={props.required}
            aria-invalid={props.error !== undefined}
            aria-describedby={props.describedBy}
            disabled={props.locked || props.disabled}
            className={cn(
              "h-9 flex-1 justify-between px-3 font-normal",
              selectedLabel === null && "text-muted-foreground",
              errorClass(props.error),
            )}
          >
            <span className="truncate">{selectedLabel ?? props.placeholder}</span>
            <ChevronsUpDown className="size-4 shrink-0 opacity-50" aria-hidden="true" />
          </Button>
        </PopoverTrigger>
        <PopoverContent className="w-[var(--radix-popover-trigger-width)] p-0" align="start">
          <Command shouldFilter={extra.onSearch === undefined} label={`Search ${props.fieldLabel}`}>
            <CommandInput
              value={query}
              placeholder={extra.searchPlaceholder ?? props.placeholder}
              onValueChange={setQuery}
            />
            <CommandList aria-label={props.fieldLabel}>
              <CommandEmpty>No matches</CommandEmpty>
              {options.map((option) => (
                <CommandItem
                  key={option.id}
                  value={`${option.label} ${option.id}`}
                  keywords={[option.label, option.id]}
                  onSelect={() => pick(option)}
                >
                  <Check
                    className={cn(
                      "size-4 shrink-0",
                      option.id === selectedId ? "opacity-100" : "opacity-0",
                    )}
                    aria-hidden="true"
                  />
                  {option.label}
                </CommandItem>
              ))}
            </CommandList>
          </Command>
          {pending ? (
            <p
              className="border-t border-border px-3 py-1 text-sm text-muted-foreground"
              role="status"
            >
              Searching…
            </p>
          ) : null}
        </PopoverContent>
      </Popover>
      {selectedId !== null && !props.locked ? (
        <Button
          type="button"
          variant="ghost"
          size="icon"
          aria-label={`Clear ${props.fieldLabel}`}
          onClick={() => {
            onChange(null);
            setQuery("");
          }}
        >
          <X className="size-4" aria-hidden="true" />
        </Button>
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
    def.options?.placeholder !== undefined ? String(def.options.placeholder) : "Search…";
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
