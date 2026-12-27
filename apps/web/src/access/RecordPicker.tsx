import { useI18n } from "@justerp/engine";
import { Button, Input, Label } from "@justerp/ui";
import { useRef, useState, type JSX, type KeyboardEvent } from "react";
import { getApi } from "../app/api.js";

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
  onPick: (id: string, label: string) => void;
  onSearchText?: (text: string) => void;
  problem?: string;
}): JSX.Element {
  const { t } = useI18n();
  const [query, setQuery] = useState("");
  const [label, setLabel] = useState<string | null>(value);
  const [options, setOptions] = useState<{ id: string; name: string }[]>([]);
  const [searching, setSearching] = useState(false);
  const [nothingFound, setNothingFound] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const input = useRef<HTMLInputElement>(null);
  // Counts the searches: the answer to an earlier one must not offer its records.
  const latest = useRef(0);

  function changeQuery(text: string): void {
    setQuery(text);
    onSearchText?.(text);
  }

  async function onSearch(text: string): Promise<void> {
    const search = ++latest.current;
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
      const result = await getApi().searchLinks(entity, text, { limit: 8 });
      if (search !== latest.current) return;
      setOptions(
        result.items.map((item) => ({
          id: item.id,
          name: item.name ?? item.id,
        })),
      );
      setNothingFound(result.items.length === 0);
    } catch {
      if (search !== latest.current) return;
      setError(t("access.user_permissions.search_failed"));
      setOptions([]);
    } finally {
      if (search === latest.current) setSearching(false);
    }
  }

  function pick(option: { id: string; name: string }): void {
    latest.current += 1;
    onPick(option.id, option.name);
    setLabel(option.name);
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
                aria-label={t("access.user_permissions.pick_record", { name: option.name })}
              >
                <span className="min-w-0 flex-1 break-words text-start">{option.name}</span>
              </Button>
            </li>
          ))}
        </ul>
      )}
      {label !== null && value !== null && (
        <p className="text-xs text-muted-foreground">
          {t("access.user_permissions.selected_record", { label })}{" "}
          <span className="font-mono">({value.slice(0, 8)}…)</span>
        </p>
      )}
    </div>
  );
}
