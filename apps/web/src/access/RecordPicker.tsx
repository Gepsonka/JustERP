import { useI18n } from "@justerp/engine";
import { Button, Input, Label, linkTitleText, type LinkOption } from "@justerp/ui";
import { useQueryClient } from "@tanstack/react-query";
import { useRef, useState, type JSX, type KeyboardEvent } from "react";
import { searchTarget } from "../views/linkExtras.js";

/** Results on the screen at once; more text finds the others. */
const MAX_OPTIONS = 8;

interface Picked {
  id: string;
  title: string;
  /** The number, where the title is something else: two customers can have one name. */
  number: string | null;
}

function called({ title, number }: Picked): string {
  return number === null ? title : `${title} (${number})`;
}

/**
 * Record-value picker over the link search endpoint (permission-filtered).
 * Text in the search is no choice: a form that must not lose it hears about it
 * through `onSearchText`, and says so in `problem`.
 */
export function RecordPicker({
  id,
  entity,
  value,
  onPick,
  onSearchText,
  problem,
}: {
  id: string;
  entity: string;
  value: string | null;
  onPick: (id: string) => void;
  onSearchText?: (text: string) => void;
  problem?: string;
}): JSX.Element {
  const { t, language } = useI18n();
  const queryClient = useQueryClient();
  const [query, setQuery] = useState("");
  const [picked, setPicked] = useState<Picked | null>(null);
  const [options, setOptions] = useState<Picked[]>([]);
  const [searching, setSearching] = useState(false);
  const [nothingFound, setNothingFound] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const input = useRef<HTMLInputElement>(null);
  // The search that runs: the answer to an earlier one must not offer its records.
  const running = useRef<AbortController | null>(null);

  function toPicked({ id: recordId, label, name }: LinkOption): Picked {
    return {
      id: recordId,
      title: linkTitleText(t, { title: label }),
      number: name === undefined || name === label ? null : name,
    };
  }

  function changeQuery(text: string): void {
    setQuery(text);
    onSearchText?.(text);
  }

  async function onSearch(text: string): Promise<void> {
    running.current?.abort();
    const search = new AbortController();
    running.current = search;
    changeQuery(text);
    setNothingFound(false);
    if (text.trim() === "" || entity === "") {
      setOptions([]);
      setSearching(false);
      return;
    }
    setSearching(true);
    setError(null);
    try {
      const found = await searchTarget(entity, { queryClient, language }, text, search.signal);
      setOptions(found.slice(0, MAX_OPTIONS).map(toPicked));
      setNothingFound(found.length === 0);
    } catch {
      if (search.signal.aborted) return;
      setError(t("access.user_permissions.search_failed"));
      setOptions([]);
    } finally {
      if (!search.signal.aborted) setSearching(false);
    }
  }

  function pick(option: Picked): void {
    running.current?.abort();
    setSearching(false);
    onPick(option.id);
    setPicked(option);
    changeQuery("");
    setOptions([]);
    // The button that was pressed is gone.
    input.current?.focus();
  }

  /** Enter takes the only result. It never submits the form around the search. */
  function onKeyDown(event: KeyboardEvent): void {
    if (event.key !== "Enter") return;
    event.preventDefault();
    const [only, ...others] = options;
    if (only !== undefined && others.length === 0 && !searching) pick(only);
  }

  return (
    <div className="flex flex-col gap-1.5">
      <Label htmlFor={id}>{t("access.user_permissions.record_label")}</Label>
      <Input
        id={id}
        ref={input}
        value={query}
        aria-invalid={problem !== undefined}
        aria-describedby={problem === undefined ? undefined : `${id}-problem`}
        onKeyDown={onKeyDown}
        disabled={entity === ""}
        onChange={(event) => void onSearch(event.target.value)}
        placeholder={
          entity === ""
            ? t("access.user_permissions.pick_entity_first")
            : t("access.user_permissions.search_records")
        }
        autoComplete="off"
      />
      {problem !== undefined && (
        <p id={`${id}-problem`} role="alert" className="text-xs text-destructive">
          {problem}
        </p>
      )}
      <div aria-live="polite">
        {searching && (
          <p role="status" className="text-xs text-muted-foreground">
            {t("access.user_permissions.searching")}
          </p>
        )}
        {nothingFound && !searching && (
          <p role="status" className="text-xs text-muted-foreground">
            {t("access.user_permissions.no_records")}
          </p>
        )}
        {error !== null && (
          <p role="alert" className="text-xs text-destructive">
            {error}
          </p>
        )}
      </div>
      {options.length > 0 && (
        <ul
          aria-label={t("access.user_permissions.record_options")}
          className="flex max-h-48 flex-col gap-1 overflow-y-auto"
        >
          {options.map((option) => (
            <li key={option.id}>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="h-auto w-full justify-start whitespace-normal"
                onClick={() => pick(option)}
                aria-label={t("access.user_permissions.pick_record", { name: called(option) })}
              >
                <span className="min-w-0 flex-1 break-words text-start">
                  {option.title}
                  {option.number !== null && (
                    <span className="block text-xs text-muted-foreground">{option.number}</span>
                  )}
                </span>
              </Button>
            </li>
          ))}
        </ul>
      )}
      {picked !== null && picked.id === value && (
        <p className="text-xs text-muted-foreground">
          {t("access.user_permissions.selected_record", { label: called(picked) })}
        </p>
      )}
    </div>
  );
}
