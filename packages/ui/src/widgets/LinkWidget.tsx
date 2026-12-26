import { type WidgetProps, fieldLabel } from "@justerp/engine";
import { Check, ChevronsUpDown, X } from "lucide-react";
import { type JSX, type KeyboardEvent, useRef, useState } from "react";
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
import { useUiText } from "../text.js";
import { useIsCompact } from "../use-media-query.js";
import { FieldShell, errorClass, isLocked } from "./field.js";
import { type LoadLabel, useLinkLabel, writeLinkLabelCache } from "./link-labels.js";
import { moveFocus } from "./move-focus.js";
import { onlyMatch, useLinkSearch } from "./useLinkSearch.js";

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
   * Resolve the display title of a stored id. The widget caches answers
   * across instances, so rows holding the same link ask once per id.
   */
  loadLabel?: LoadLabel;
  /** Options shown before the user types. */
  initialOptions?: LinkOption[];
  /** Debounce for search requests (ms). Defaults to 250. */
  searchDelay?: number;
  /** Placeholder for the search input. */
  searchPlaceholder?: string;
}

/** Props for the shell-free combobox, shared by `link` and `dynamic_link`. */
export interface LinkComboboxProps {
  controlId?: string;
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
  /** Name of the control where no label element points at it. */
  ariaLabel?: string;
  /** `cell`: borderless, for a grid whose lines are the borders. */
  appearance?: "field" | "cell";
  /** Enter on a match also goes on to the next control. */
  advanceOnPick?: boolean;
  className?: string;
}

function optionText(option: LinkOption): string {
  return `${option.label} ${option.name ?? ""} ${option.id}`;
}

/** Text typed on the closed box starts a search with it. AltGr (Ctrl+Alt) types letters too. */
function startsSearch(event: KeyboardEvent): boolean {
  if (event.key.length !== 1 || event.key === " " || event.metaKey) return false;
  return !event.ctrlKey || event.altKey;
}

/**
 * Shell-free async combobox: a button trigger shows the selection and a
 * popover holds a Command list that searches the target entity through
 * `onSearch`. Typing on the closed box starts the search, arrow keys move,
 * Enter picks, Tab picks and goes on to the next control, Escape closes, and
 * Backspace or Delete on the closed box clears it. Both picking keys wait for
 * the answer to what was typed last, so that a fast typist never gets the
 * match of an earlier keystroke; then only an unmistakable match is taken.
 */
export function LinkCombobox(props: LinkComboboxProps): JSX.Element {
  const { value, onChange, extra, appearance = "field" } = props;
  const { t } = useUiText();
  const compact = useIsCompact();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const search = useLinkSearch(query, extra);
  const { options } = search;
  const trigger = useRef<HTMLButtonElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const list = useRef<HTMLDivElement>(null);
  /** The focus already went where it belongs when the popover closed. */
  const focusPlaced = useRef(false);
  const selectedId = typeof value === "string" && value !== "" ? value : null;
  const storedLabel = useLinkLabel(selectedId, extra.loadLabel);
  const selectedLabel =
    selectedId === null
      ? null
      : (options.find((option) => option.id === selectedId)?.label ?? storedLabel ?? "…");

  /** Closes the search; `direction` goes on to the next or previous control. */
  function close(direction?: 1 | -1): void {
    setOpen(false);
    setQuery("");
    // On phones the sheet hands the focus back itself.
    if (compact || trigger.current === null) return;
    focusPlaced.current = true;
    if (direction === undefined) trigger.current.focus();
    else moveFocus(trigger.current, direction);
  }

  function pick(option: LinkOption, direction?: 1 | -1): void {
    writeLinkLabelCache(option.id, option.label);
    onChange(option.id);
    close(direction);
  }

  /** The search has not answered yet: look now, and take only a clear match. */
  async function pickTyped(direction?: 1 | -1): Promise<void> {
    const found = await search.searchNow(query);
    const match = found === null ? undefined : onlyMatch(found, query);
    if (match !== undefined) pick(match, direction);
  }

  function onSearchKeyDown(event: KeyboardEvent<HTMLInputElement>): void {
    if (event.nativeEvent.isComposing) return;
    const tab = event.key === "Tab" && !compact;
    if (!tab && event.key !== "Enter") return;
    const direction = tab ? (event.shiftKey ? -1 : 1) : props.advanceOnPick ? 1 : undefined;
    if (!search.settled) {
      event.preventDefault();
      void pickTyped(direction);
      return;
    }
    if (tab && query.trim() === "") {
      event.preventDefault();
      close(direction);
      return;
    }
    const active = list.current?.querySelector<HTMLElement>('[aria-selected="true"]');
    const option = options.find(({ id }) => id === active?.dataset.option);
    event.preventDefault();
    if (option !== undefined) pick(option, direction);
  }

  function onTriggerKeyDown(event: KeyboardEvent<HTMLButtonElement>): void {
    if (props.locked || event.nativeEvent.isComposing) return;
    if (startsSearch(event)) {
      // The browser would type the letter into the search box a second time.
      event.preventDefault();
      setQuery(event.key);
      setOpen(true);
    } else if ((event.key === "Backspace" || event.key === "Delete") && selectedId !== null) {
      event.preventDefault();
      onChange(null);
    }
  }

  const isOpen = open && !props.locked;
  const onOpenChange = (next: boolean): void => {
    setOpen(next);
    if (!next) setQuery("");
  };
  const inCell = appearance === "cell";
  const triggerButton = (
    <Button
      id={props.controlId}
      ref={trigger}
      type="button"
      variant={inCell ? "ghost" : "outline"}
      role="combobox"
      aria-label={props.ariaLabel}
      aria-expanded={open}
      aria-required={props.required}
      aria-invalid={props.error !== undefined}
      aria-describedby={props.describedBy}
      disabled={props.locked || props.disabled}
      onKeyDown={onTriggerKeyDown}
      className={cn(
        "h-9 flex-1 justify-between px-3 font-normal max-md:min-w-0",
        selectedLabel === null && "text-muted-foreground",
        errorClass(props.error),
        props.className,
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
          <p className="text-muted-foreground">{t("ui.link.options_failed")}</p>
          <Button type="button" variant="outline" size="sm" onClick={reset}>
            {t("ui.link.retry")}
          </Button>
        </div>
      )}
    >
      <Command
        shouldFilter={extra.onSearch === undefined}
        label={t("ui.link.search_label", { label: props.fieldLabel })}
      >
        <CommandInput
          ref={input}
          value={query}
          placeholder={extra.searchPlaceholder ?? props.placeholder}
          onValueChange={setQuery}
          onKeyDown={onSearchKeyDown}
        />
        {/* Beside the list, not in it: a listbox may only hold options. */}
        <CommandEmpty>
          {query.trim() === ""
            ? t("ui.link.type_to_search")
            : search.settled
              ? t("ui.link.no_matches")
              : t("ui.link.searching")}
        </CommandEmpty>
        <CommandList ref={list} aria-label={props.fieldLabel}>
          {options.map((option) => (
            <CommandItem
              key={option.id}
              data-option={option.id}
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
      {search.pending && options.length > 0 ? (
        <p className="border-t border-border px-3 py-1 text-sm text-muted-foreground" role="status">
          {t("ui.link.searching")}
        </p>
      ) : null}
      {search.failed && !search.pending ? (
        <p className="border-t border-border px-3 py-1 text-sm text-muted-foreground" role="status">
          {t("ui.link.search_failed")}
        </p>
      ) : null}
    </ErrorBoundary>
  );

  return (
    <div className="flex w-full items-center gap-1">
      {compact ? (
        // A popover would open under the on-screen keyboard: phones search in
        // a sheet at the top of the screen, results between field and keyboard.
        <Sheet open={isOpen} onOpenChange={onOpenChange}>
          <SheetTrigger asChild>{triggerButton}</SheetTrigger>
          <SheetContent side="top" aria-describedby={undefined} className="p-0">
            <SheetHeader className="p-4 pe-12 text-start">
              <SheetTitle className="text-base">{props.fieldLabel}</SheetTitle>
            </SheetHeader>
            {picker}
          </SheetContent>
        </Sheet>
      ) : (
        <Popover open={isOpen} onOpenChange={onOpenChange}>
          <PopoverTrigger asChild>{triggerButton}</PopoverTrigger>
          <PopoverContent
            className={cn(
              "w-[var(--radix-popover-trigger-width)] p-0",
              inCell && "min-w-[min(22rem,90vw)]",
            )}
            align="start"
            onOpenAutoFocus={(event) => {
              // Behind the letter that opened the search; the default would
              // select it, and the next letter would replace it.
              event.preventDefault();
              input.current?.focus();
              input.current?.setSelectionRange(query.length, query.length);
            }}
            onEscapeKeyDown={(event) => {
              event.preventDefault();
              // Still fading out: this Escape is for wherever the focus is now.
              if (isOpen) close();
            }}
            onCloseAutoFocus={(event) => {
              if (focusPlaced.current) event.preventDefault();
              focusPlaced.current = false;
            }}
          >
            {picker}
          </PopoverContent>
        </Popover>
      )}
      {selectedId !== null && !props.locked && !(inCell && props.required) ? (
        <Button
          type="button"
          variant="ghost"
          size="icon"
          // In a grid every button in the Tab order is one more key per row.
          tabIndex={inCell ? -1 : undefined}
          aria-label={t("ui.link.clear", { label: props.ariaLabel ?? props.fieldLabel })}
          onClick={() => {
            onChange(null);
            setQuery("");
            // This button goes away with the value.
            trigger.current?.focus();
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
  const { t } = useUiText();
  const locked = isLocked(def, props);
  const placeholder = def.options?.placeholder ?? t("ui.link.search");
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
