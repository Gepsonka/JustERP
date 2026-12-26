import { type WidgetProps, fieldLabel } from "@justerp/engine";
import { Check, ChevronsUpDown, X } from "lucide-react";
import { type JSX, useEffect, useRef, useState } from "react";
import { cn } from "../cn.js";
import { ErrorBoundary } from "../components/error-boundary.js";
import { Button } from "../components/ui/button.js";
import {
  Command,
  CommandEmpty,
  CommandInput,
  CommandItem,
  CommandList,
} from "../components/ui/command.js";
import { Popover, PopoverContent, PopoverTrigger } from "../components/ui/popover.js";
import {
  Sheet,
  SheetContent,
  SheetHeader,
  SheetTitle,
  SheetTrigger,
} from "../components/ui/sheet.js";
import { useIsCompact } from "../use-media-query.js";
import { FieldShell, errorClass, isLocked } from "./field.js";

/** One searchable target of a `link` field. */
export interface LinkOption {
  id: string;
  /** Display title (the target's title field, else `name`, else the id). */
  label: string;
  /** Naming-series `name` shown next to the title when it differs. */
  name?: string | null;
}

/** Extra props the renderer may pass; all optional so registry use still works. */
export interface LinkWidgetExtra {
  /**
   * Search the target entity through `GET /api/v1/resource/{entity}/search`.
   * Without it the Command input filters `initialOptions` locally, so the
   * widget works before the API callback is wired.
   */
  onSearch?: (query: string, signal: AbortSignal) => Promise<LinkOption[]>;
  /**
   * Resolve the display title of a stored id (a get/search by id). The
   * widget caches answers across instances, so a list of rows holding the
   * same link fires one request per id, not one per row.
   */
  loadLabel?: (id: string, signal: AbortSignal) => Promise<string | null>;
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
 * How long a resolved link title stays valid. Renames (here, in another
 * tab, or by someone else) must show up without a reload, and a short TTL
 * bounds any cross-user or cross-tenant leakage even if a clear is missed.
 * `null` (an unreadable record) gets the same TTL so a granted record
 * becomes visible promptly.
 */
export const LINK_LABEL_TTL_MS = 60_000;

/**
 * Display titles resolved through `loadLabel`, shared by every combobox on
 * the page: opening ten rows linked to the same document resolves its title
 * once. Test-only reset lives next to the cache so suites stay isolated.
 */
const linkLabelCache = new Map<string, { label: string | null; at: number }>();

export function clearLinkLabelCache(): void {
  linkLabelCache.clear();
}

function readLinkLabelCache(id: string, now: number = Date.now()): string | null | undefined {
  const entry = linkLabelCache.get(id);
  if (entry === undefined) return undefined;
  if (now - entry.at >= LINK_LABEL_TTL_MS) {
    linkLabelCache.delete(id);
    return undefined;
  }
  return entry.label;
}

function writeLinkLabelCache(id: string, label: string | null, now: number = Date.now()): void {
  linkLabelCache.set(id, { label, at: now });
}

/**
 * Display title of a stored link id for read-only text: `null` while it
 * loads, the raw id when it cannot be read. Shares the comboboxes' cache.
 */
export function useLinkLabel(id: string, loadLabel: LinkWidgetExtra["loadLabel"]): string | null {
  const [loaded, setLoaded] = useState<{ id: string; label: string } | null>(null);
  // The caller builds a fresh loader every render; only a new id reloads.
  const loader = useRef(loadLabel);
  useEffect(() => {
    loader.current = loadLabel;
  });
  useEffect(() => {
    const load = loader.current;
    const cached = readLinkLabelCache(id);
    const controller = new AbortController();
    const label =
      cached !== undefined
        ? Promise.resolve(cached)
        : load === undefined
          ? Promise.resolve(null)
          : load(id, controller.signal).then((found) => {
              if (!controller.signal.aborted) writeLinkLabelCache(id, found);
              return found;
            });
    label
      .catch(() => null)
      .then((found) => {
        if (!controller.signal.aborted) setLoaded({ id, label: found ?? id });
      })
      .catch(() => undefined);
    return () => controller.abort();
  }, [id]);
  return loaded?.id === id ? loaded.label : null;
}

function optionText(option: LinkOption): string {
  return `${option.label} ${option.name ?? ""} ${option.id}`;
}

/**
 * Shell-free async combobox: a button trigger shows the selection and a
 * popover holds a Command list that searches the target entity through
 * `onSearch` (debounced, stale requests aborted). Arrow keys move, Enter
 * picks, Escape closes, Home/End jump to the first/last match. Loading,
 * empty and failed searches each render their own status line; results show
 * the title plus the naming-series `name`, and a stored UUID resolves its
 * title through `loadLabel` on mount.
 */
export function LinkCombobox(props: LinkComboboxProps): JSX.Element {
  const { value, onChange, extra } = props;
  const compact = useIsCompact();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [options, setOptions] = useState<LinkOption[]>(extra.initialOptions ?? []);
  const [activeValue, setActiveValue] = useState<string | undefined>(undefined);
  const [pending, setPending] = useState(false);
  const [searchFailed, setSearchFailed] = useState(false);
  const [resolvedLabels, setResolvedLabels] = useState<Record<string, string>>({});
  // The renderer builds a fresh `extra` object every render: mirror it into
  // a ref so typing (which rerenders the form) cannot starve the debounce.
  const extraRef = useRef(extra);
  // eslint-disable-next-line react-hooks/refs -- pre-existing ref read during render; moving it into state changes re-render timing
  extraRef.current = extra;
  const abortRef = useRef<AbortController | null>(null);
  const labelLoadRef = useRef<{ id: string; controller: AbortController } | null>(null);
  const selectedId = typeof value === "string" ? value : null;
  const selectedLabel =
    selectedId === null
      ? null
      : (options.find((option) => option.id === selectedId)?.label ??
        resolvedLabels[selectedId] ??
        readLinkLabelCache(selectedId) ??
        selectedId);

  useEffect(() => {
    setOptions(extraRef.current.initialOptions ?? []);
  }, [extra.initialOptions]);

  useEffect(() => {
    const { onSearch, searchDelay = 250, initialOptions = [] } = extraRef.current;
    if (onSearch === undefined || query.trim() === "") {
      abortRef.current?.abort();
      setPending(false);
      setSearchFailed(false);
      setOptions(initialOptions);
      return;
    }
    const timer = setTimeout(() => {
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;
      setPending(true);
      setSearchFailed(false);
      onSearch(query, controller.signal)
        .then((found) => {
          if (!controller.signal.aborted) {
            setOptions(found);
            setActiveValue(undefined);
          }
        })
        .catch(() => {
          // Aborted keystrokes stay silent; a failed search keeps the
          // previous options behind an error status line.
          if (!controller.signal.aborted) setSearchFailed(true);
        })
        .finally(() => {
          if (!controller.signal.aborted) setPending(false);
        });
    }, searchDelay);
    return () => {
      clearTimeout(timer);
    };
  }, [query, extra.searchDelay, extra.initialOptions, extra.onSearch]);

  useEffect(() => {
    return () => {
      abortRef.current?.abort();
    };
  }, []);

  useEffect(() => {
    if (selectedId === null) return;
    if (
      options.some((option) => option.id === selectedId) ||
      resolvedLabels[selectedId] !== undefined ||
      readLinkLabelCache(selectedId) !== undefined
    ) {
      return;
    }
    const loadLabel = extraRef.current.loadLabel;
    if (loadLabel === undefined) return;
    // A rerender (fresh `extra` identity, fresh `options` array) must not
    // restart the in-flight lookup — but a StrictMode remount aborts it via
    // the unmount cleanup below, so an aborted load must be retried.
    // Only a different id supersedes a live lookup.
    const live = labelLoadRef.current;
    if (live?.id === selectedId && !live.controller.signal.aborted) return;
    live?.controller.abort();
    const controller = new AbortController();
    labelLoadRef.current = { id: selectedId, controller };
    loadLabel(selectedId, controller.signal)
      .then((label) => {
        if (controller.signal.aborted || labelLoadRef.current?.controller !== controller) return;
        labelLoadRef.current = null;
        writeLinkLabelCache(selectedId, label);
        if (label !== null) {
          setResolvedLabels((prev) => ({ ...prev, [selectedId]: label }));
        }
      })
      .catch(() => {
        // A record the caller cannot read (or a failed lookup) keeps its
        // raw id as the label — the server still validates on save.
        if (labelLoadRef.current?.controller === controller) labelLoadRef.current = null;
      });
    // No per-run cleanup abort: rerenders must not cancel the lookup, only
    // a new id (above) or unmount (below) does.
    // Intentionally not depending on `extra.loadLabel`: the loader identity
    // changes every render (fresh `extra` object) while resolution is keyed
    // by id through the shared cache, so a new identity must not refetch.
  }, [selectedId, options, resolvedLabels]);

  useEffect(() => {
    return () => {
      labelLoadRef.current?.controller.abort();
    };
  }, []);

  const pick = (option: LinkOption): void => {
    onChange(option.id);
    setOpen(false);
    setQuery("");
  };

  const jumpToEdge = (direction: "first" | "last"): void => {
    const edge = direction === "first" ? options[0] : options[options.length - 1];
    if (edge !== undefined) setActiveValue(optionText(edge));
  };

  const isOpen = open && !props.locked;
  const trigger = (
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
        "h-9 flex-1 justify-between px-3 font-normal max-md:min-w-0",
        selectedLabel === null && "text-muted-foreground",
        errorClass(props.error),
      )}
    >
      <span className="truncate">{selectedLabel ?? props.placeholder}</span>
      <ChevronsUpDown className="size-4 shrink-0 opacity-50" aria-hidden="true" />
    </Button>
  );
  // A bad search payload must blank the option list, never the form: the
  // picker owns its boundary with an inline retry.
  const picker = (
    <ErrorBoundary
      name="link-popover"
      fallback={({ reset }) => (
        <div role="alert" className="flex flex-col items-start gap-1 p-3 text-sm">
          <p className="text-muted-foreground">Could not load options.</p>
          <Button type="button" variant="outline" size="sm" onClick={reset}>
            Retry
          </Button>
        </div>
      )}
    >
      <Command
        value={activeValue}
        onValueChange={setActiveValue}
        // eslint-disable-next-line react-hooks/refs -- pre-existing ref read during render; moving it into state changes re-render timing
        shouldFilter={extraRef.current.onSearch === undefined}
        label={`Search ${props.fieldLabel}`}
      >
        <CommandInput
          value={query}
          placeholder={extra.searchPlaceholder ?? props.placeholder}
          onValueChange={setQuery}
          onKeyDown={(event) => {
            if (event.key === "Home") {
              event.preventDefault();
              jumpToEdge("first");
            } else if (event.key === "End") {
              event.preventDefault();
              jumpToEdge("last");
            }
          }}
        />
        {/* Beside the list, not in it: a listbox may only hold options. */}
        <CommandEmpty>{query.trim() === "" ? "Type to search" : "No matches"}</CommandEmpty>
        <CommandList aria-label={props.fieldLabel}>
          {options.map((option) => (
            <CommandItem
              key={option.id}
              value={optionText(option)}
              keywords={[option.label, option.name ?? "", option.id]}
              onSelect={() => pick(option)}
            >
              <Check
                className={cn(
                  "size-4 shrink-0",
                  option.id === selectedId ? "opacity-100" : "opacity-0",
                )}
                aria-hidden="true"
              />
              <span className="truncate">{option.label}</span>
              {option.name !== undefined && option.name !== null && option.name !== "" && (
                <span className="ml-auto shrink-0 text-xs text-muted-foreground">
                  {option.name}
                </span>
              )}
            </CommandItem>
          ))}
        </CommandList>
      </Command>
      {pending ? (
        <p className="border-t border-border px-3 py-1 text-sm text-muted-foreground" role="status">
          Searching…
        </p>
      ) : null}
      {searchFailed && !pending ? (
        <p className="border-t border-border px-3 py-1 text-sm text-muted-foreground" role="status">
          Search failed — try again.
        </p>
      ) : null}
    </ErrorBoundary>
  );

  return (
    <div className="flex w-full items-center gap-1">
      {compact ? (
        // A popover would open under the on-screen keyboard: phones search in
        // a sheet at the top of the screen, results between field and keyboard.
        <Sheet open={isOpen} onOpenChange={setOpen}>
          <SheetTrigger asChild>{trigger}</SheetTrigger>
          <SheetContent side="top" aria-describedby={undefined} className="p-0">
            <SheetHeader className="p-4 pe-12 text-start">
              <SheetTitle className="text-base">{props.fieldLabel}</SheetTitle>
            </SheetHeader>
            {picker}
          </SheetContent>
        </Sheet>
      ) : (
        <Popover open={isOpen} onOpenChange={setOpen}>
          <PopoverTrigger asChild>{trigger}</PopoverTrigger>
          <PopoverContent className="w-[var(--radix-popover-trigger-width)] p-0" align="start">
            {picker}
          </PopoverContent>
        </Popover>
      )}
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
 * `options.target`; searching and stored-value titles are injected through
 * `onSearch` / `loadLabel`, and the value sent to the API is the plain UUID.
 */
export function LinkWidget(props: WidgetProps & LinkWidgetExtra): JSX.Element {
  const { def, value, onChange, error } = props;
  const locked = isLocked(def, props);
  const placeholder = def.options?.placeholder ?? "Search…";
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
