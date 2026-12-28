import { type WidgetProps, fieldLabel, needsValue } from "@justerp/engine";
import { Check, ChevronsUpDown } from "lucide-react";
import { type JSX, type KeyboardEvent, useEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";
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
import { ClearButton } from "./ClearButton.js";
import { FieldShell, errorClass, isLocked, isReadOnly } from "./field.js";
import { type LoadLabel, linkTitleText, useLinkLabel, writeLinkLabelCache } from "./link-labels.js";
import { moveFocus } from "./move-focus.js";
import { linkId, linkProblem } from "./pending-links.js";
import {
  PendingLinksScope,
  useLinkOwner,
  usePendingLink,
  usePendingLinks,
} from "./PendingLinksScope.js";
import { ReadOnlyField } from "./ReadOnlyField.js";
import { searchLocally, useLinkSearch } from "./useLinkSearch.js";

/** One searchable target of a `link` field. */
export interface LinkOption {
  id: string;
  /** Display title (the target's title field, else `name`), `""` for a record without one. */
  label: string;
  /** Naming-series `name` shown next to the title when it differs. */
  name?: string | null;
  /** Other values the record is searched by, such as an item's code. */
  codes?: string[];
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
  /** The value is only shown, by its name. */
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
 * Backspace or Delete on the closed box clears it. Neither key waits for the
 * search: when it has not answered what was typed last, the text stays in the
 * box as pending ({@link PendingLinks}) and its record follows. A click
 * elsewhere leaves the text in the same way, but never picks: the first match
 * is marked by itself, so nobody may have chosen it.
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
  const popover = useRef<HTMLDivElement>(null);
  /** The focus already went where it belongs when the popover closed. */
  const focusPlaced = useRef(false);
  const links = usePendingLinks();
  const { place, link: typed } = usePendingLink(props.fieldName);
  const selectedId = linkId(value);
  // In a row the table is the owner: it stays when the cell or its sheet is gone.
  useLinkOwner(place.row === undefined ? props.fieldName : null, {
    read: () => selectedId,
    write: (_, id) => onChange(id),
  });
  const storedLabel = useLinkLabel(selectedId, extra.loadLabel);
  const filled = selectedId !== null || typed !== null;
  const inCell = appearance === "cell";
  const titleOf = (option: LinkOption): string => linkTitleText(t, { title: option.label });
  const foundOption = options.find(({ id }) => id === selectedId);
  const selectedLabel =
    selectedId === null ? null : foundOption === undefined ? storedLabel : titleOf(foundOption);

  const isOpen = open && !props.locked;

  /** Searching again takes over from an answer that is still on its way. */
  function openWith(text: string): void {
    if (typed?.state === "searching") dropTyped();
    focusPlaced.current = false;
    setQuery(text);
    setOpen(true);
  }

  /** Behind what is there: the letter that opened the search must not be selected. */
  function focusSearch(): void {
    input.current?.focus();
    input.current?.setSelectionRange(input.current.value.length, input.current.value.length);
  }

  function clear(): void {
    links.cancel(place);
    onChange(null);
  }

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

  function take(option: LinkOption): void {
    links.cancel(place);
    writeLinkLabelCache(option.id, option.label);
    onChange(option.id);
  }

  /** The value stays; a row that held nothing but the typed text is empty again. */
  function dropTyped(): void {
    if (typed === null) return;
    links.cancel(place);
    if (inCell) onChange(value);
  }

  /** Goes on with the text as it is: its record follows, or a message does. */
  function leaveTyped(text: string): void {
    if (search.settled && options.length === 0) {
      links.refuse(place, text, selectedId);
      return;
    }
    const lookUp = extra.onSearch ?? ((wanted: string) => searchLocally(options, wanted));
    links.ask(place, { text, value: selectedId, search: lookUp });
  }

  /** Takes the marked match, or goes on with the text; `false` when there is neither. */
  function takeOrLeave(): boolean {
    const active = list.current?.querySelector<HTMLElement>('[aria-selected="true"]');
    const option = search.settled
      ? options.find(({ id }) => id === active?.dataset.option)
      : undefined;
    const text = query.trim();
    if (option !== undefined) take(option);
    else if (text !== "") leaveTyped(text);
    else return false;
    return true;
  }

  /** Clicking elsewhere keeps the text, never the marked match; the focus goes where the click was. */
  function onInteractOutside(): void {
    const text = query.trim();
    // Closing with a key moves the focus out as well.
    if (focusPlaced.current || !isOpen || text === "") return;
    leaveTyped(text);
  }

  // The popover hears of a click only after what was clicked has acted, and a
  // button would have sent the old value by then. Not on the press either: the
  // form changes with the text, and the button could move away under the mouse
  // or finger. A finger that scrolls makes no click.
  const leave = useRef<() => void>(() => undefined);
  useEffect(() => {
    leave.current = () => {
      onInteractOutside();
      focusPlaced.current = true;
      setOpen(false);
      setQuery("");
    };
  });
  useEffect(() => {
    if (!isOpen || compact) return;
    const onClick = ({ target }: MouseEvent): void => {
      const parts = [trigger.current, popover.current];
      if (!(target instanceof Node) || parts.some((part) => part?.contains(target))) return;
      // At once: the handler of what was clicked must see the text.
      flushSync(() => leave.current());
    };
    document.addEventListener("click", onClick, true);
    return () => document.removeEventListener("click", onClick, true);
  }, [isOpen, compact]);
  // A tab takes this box off the page on the press, before there is a click.
  useEffect(() => () => leave.current(), []);

  function onSearchKeyDown(event: KeyboardEvent<HTMLInputElement>): void {
    if (event.nativeEvent.isComposing) return;
    const tab = event.key === "Tab" && !compact;
    if (!tab && event.key !== "Enter") return;
    event.preventDefault();
    const direction = tab ? (event.shiftKey ? -1 : 1) : props.advanceOnPick ? 1 : undefined;
    if ((tab && query.trim() === "") || takeOrLeave()) close(direction);
  }

  function onTriggerKeyDown(event: KeyboardEvent<HTMLButtonElement>): void {
    if (props.locked || event.nativeEvent.isComposing) return;
    if (startsSearch(event)) {
      // The browser would type the letter into the search box a second time.
      event.preventDefault();
      openWith(event.key);
    } else if ((event.key === "Backspace" || event.key === "Delete") && filled) {
      event.preventDefault();
      clear();
    } else if (event.key === "Escape" && typed !== null) {
      event.preventDefault();
      dropTyped();
    }
  }

  // Opened again while the box before it still fades out: nothing else moves
  // the focus into it then, and the next letter would start over.
  useEffect(() => {
    if (isOpen) focusSearch();
  }, [isOpen]);
  const onOpenChange = (next: boolean): void => {
    if (next) {
      openWith(typed?.text ?? "");
      return;
    }
    setOpen(false);
    setQuery("");
  };
  if (props.readOnly === true) {
    return (
      <ReadOnlyField
        id={props.controlId}
        describedBy={props.describedBy}
        text={typed?.text ?? selectedLabel ?? ""}
        invalid={props.error !== undefined}
      />
    );
  }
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
      aria-busy={typed?.state === "searching" ? true : undefined}
      disabled={props.locked || props.disabled}
      onKeyDown={onTriggerKeyDown}
      className={cn(
        "h-9 min-w-0 flex-1 justify-between px-3 font-normal",
        // Typed, but no record yet: not the look of a value that is there.
        (selectedLabel === null || typed?.state === "searching") && "text-muted-foreground",
        errorClass(props.error),
        props.className,
      )}
    >
      <span className="truncate">{typed?.text ?? selectedLabel ?? props.placeholder}</span>
      <ChevronsUpDown
        // In a narrow grid the name needs the room more.
        className={cn("size-4 shrink-0 opacity-50", inCell && "max-xl:hidden")}
        aria-hidden="true"
      />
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
            : search.failed
              ? t("ui.link.search_failed")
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
              onSelect={() => {
                take(option);
                close();
              }}
            >
              <Check
                className={cn(
                  "size-4 shrink-0",
                  option.id === selectedId ? "opacity-100" : "opacity-0",
                )}
                aria-hidden="true"
              />
              <span className="truncate">{titleOf(option)}</span>
              {option.name !== undefined && option.name !== null && option.name !== "" && (
                <span className="ml-auto shrink-0 text-xs text-muted-foreground">
                  {option.name}
                </span>
              )}
            </CommandItem>
          ))}
        </CommandList>
      </Command>
      {options.length > 0 && (search.pending || search.failed) ? (
        <p className="border-t border-border px-3 py-1 text-sm text-muted-foreground" role="status">
          {t(search.pending ? "ui.link.searching" : "ui.link.search_failed")}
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
          <SheetContent
            side="top"
            aria-describedby={undefined}
            className="p-0"
            onInteractOutside={onInteractOutside}
          >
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
            ref={popover}
            className={cn(
              "w-[var(--radix-popover-trigger-width)] p-0",
              inCell && "min-w-[min(22rem,90vw)]",
            )}
            align="start"
            onInteractOutside={onInteractOutside}
            onOpenAutoFocus={(event) => {
              event.preventDefault();
              focusSearch();
            }}
            onEscapeKeyDown={(event) => {
              event.preventDefault();
              // Still fading out: this Escape is for wherever the focus is now.
              if (!isOpen) return;
              dropTyped();
              close();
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
      {filled && !props.locked && !(inCell && props.required) ? (
        <ClearButton
          label={props.ariaLabel ?? props.fieldLabel}
          // In a grid every button in the Tab order is one more key per row.
          tabIndex={inCell ? -1 : undefined}
          onClear={() => {
            clear();
            // This button goes away with the value.
            trigger.current?.focus();
          }}
        />
      ) : null}
    </div>
  );
}

/**
 * Async combobox for `link` fields. The target entity comes from
 * `options.target`; searching and stored-value titles are injected through
 * `onSearch` / `loadLabel`, and the value sent to the API is the plain UUID.
 * Outside a form, whatever sends the value must wait for the name that was
 * typed last: {@link useAfterLinks}.
 */
export function LinkWidget(props: WidgetProps & LinkWidgetExtra): JSX.Element {
  return (
    <PendingLinksScope>
      <LinkField {...props} />
    </PendingLinksScope>
  );
}

function LinkField(props: WidgetProps & LinkWidgetExtra): JSX.Element {
  const { def, value, onChange } = props;
  const { t } = useUiText();
  const error = useLinkError(def.name, props.error);
  return (
    <FieldShell def={def} error={error}>
      {(controlId, describedBy) => (
        <LinkCombobox
          controlId={controlId}
          describedBy={describedBy}
          fieldName={def.name}
          fieldLabel={fieldLabel(def)}
          required={needsValue(def)}
          locked={isLocked(def, props)}
          readOnly={isReadOnly(def, props)}
          disabled={props.disabled}
          error={error}
          placeholder={def.options?.placeholder ?? t("ui.link.search")}
          value={value}
          onChange={onChange}
          extra={props}
        />
      )}
    </FieldShell>
  );
}

/** What the field says: a typed text that waits comes before "is required". */
export function useLinkError(field: string, error: string | undefined): string | undefined {
  const { t } = useUiText();
  const { link } = usePendingLink(field);
  return link === null ? error : (linkProblem(t, link) ?? undefined);
}
