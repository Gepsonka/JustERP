import { useI18n } from "@justerp/engine";
import { Button, Input, Label } from "@justerp/ui";
import { useState, type JSX } from "react";
import { getApi } from "../app/api.js";

/** Record-value picker over the link search endpoint (permission-filtered). */
export function RecordPicker({
  id,
  entity,
  value,
  onPick,
}: {
  id: string;
  entity: string;
  value: string | null;
  onPick: (id: string, label: string) => void;
}): JSX.Element {
  const { t } = useI18n();
  const [query, setQuery] = useState("");
  const [label, setLabel] = useState<string | null>(value);
  const [options, setOptions] = useState<{ id: string; name: string }[]>([]);
  const [searching, setSearching] = useState(false);
  const [nothingFound, setNothingFound] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function onSearch(text: string): Promise<void> {
    setQuery(text);
    setNothingFound(false);
    if (text.trim() === "" || entity === "") {
      setOptions([]);
      return;
    }
    setSearching(true);
    setError(null);
    try {
      const result = await getApi().searchLinks(entity, text, { limit: 8 });
      setOptions(
        result.items.map((item) => ({
          id: item.id,
          name: item.name ?? item.id,
        })),
      );
      setNothingFound(result.items.length === 0);
    } catch {
      setError(t("access.user_permissions.search_failed"));
      setOptions([]);
    } finally {
      setSearching(false);
    }
  }

  return (
    <div className="flex flex-col gap-1.5">
      <Label htmlFor={id}>{t("access.user_permissions.record_label")}</Label>
      <Input
        id={id}
        value={query}
        disabled={entity === ""}
        onChange={(event) => void onSearch(event.target.value)}
        placeholder={
          entity === ""
            ? t("access.user_permissions.pick_entity_first")
            : t("access.user_permissions.search_records")
        }
        autoComplete="off"
      />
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
                onClick={() => {
                  onPick(option.id, option.name);
                  setLabel(option.name);
                  setQuery("");
                  setOptions([]);
                }}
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
