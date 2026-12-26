import { choiceList, type FieldDef, needsValue } from "@justerp/engine";
import type { ComponentPropsWithoutRef, JSX } from "react";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "../components/ui/select.js";
import { useUiText } from "../text.js";

/** Radix keeps the empty string for "nothing chosen": no choice may have it. */
const NO_VALUE = "__none";

/**
 * The choices of a `select` field, in a form and in a cell of a grid. A
 * field that needs no value has "No value" as its first choice, and Backspace
 * or Delete on the closed box empties it, as in a link field.
 */
export function ChoiceSelect({
  def,
  value,
  onChange,
  disabled,
  ...trigger
}: {
  def: FieldDef;
  value: unknown;
  onChange: (value: string | null) => void;
  disabled?: boolean;
} & Omit<ComponentPropsWithoutRef<typeof SelectTrigger>, "value" | "onChange">): JSX.Element {
  const { t } = useUiText();
  const text = typeof value === "string" ? value : "";
  const needed = needsValue(def);
  return (
    <Select
      value={text}
      required={needed}
      disabled={disabled}
      onValueChange={(next) => {
        // Radix reports "" by itself when the value is not among the choices.
        if (next !== "") onChange(next === NO_VALUE ? null : next);
      }}
    >
      <SelectTrigger
        {...trigger}
        onKeyDown={(event) => {
          if (needed || text === "" || !["Backspace", "Delete"].includes(event.key)) return;
          event.preventDefault();
          onChange(null);
        }}
      >
        <SelectValue placeholder="—" />
      </SelectTrigger>
      <SelectContent>
        {needed ? null : (
          <SelectItem value={NO_VALUE} className="text-muted-foreground">
            {t("ui.select.no_value")}
          </SelectItem>
        )}
        {choiceList(def).map((choice) => (
          <SelectItem key={choice.value} value={choice.value}>
            {choice.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}
