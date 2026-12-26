import { ambiguousDecimalInput, parseDecimalInput } from "@justerp/engine";
import { useRef, useState } from "react";
import { useUiText } from "../text.js";

export interface NumberDraft {
  /** Text for the input: what is being typed, the plain value, or the formatted one. */
  text: string;
  /** What the last pasted number was taken for, if it can mean two things. */
  notice: string | null;
  onFocus: () => void;
  onPaste: () => void;
  onType: (text: string) => void;
  onBlur: () => void;
}

export interface NumberDraftOptions<TValue> {
  value: TValue;
  /** The value as it is edited (no grouping, no currency). */
  plain: string;
  /** The value as it is read. */
  formatted: string;
  parse: (text: string) => TValue;
  /** Says how a pasted number was read that has two meanings (`1.234`). */
  explain?: (text: string) => string | null;
  onChange: (value: TValue) => void;
}

/**
 * Typing into a number field. Every keystroke is written to the form, so the
 * form knows about the edit at once: a live update can not slip in under it,
 * and nothing is lost when the field goes away without a blur. The typed
 * text itself stays as it is (`1.` or `1,50`) until the field is left, unless
 * the value changes from outside (discard, reload).
 */
export function useNumberDraft<TValue extends string | number | null>({
  value,
  plain,
  formatted,
  parse,
  explain,
  onChange,
}: NumberDraftOptions<TValue>): NumberDraft {
  const [focused, setFocused] = useState(false);
  const [draft, setDraft] = useState<{ text: string; value: TValue } | null>(null);
  const pasted = useRef(false);
  const [notice, setNotice] = useState<{ text: string; value: TValue } | null>(null);
  const [seen, setSeen] = useState(value);
  if (value !== seen) {
    setSeen(value);
    if (draft !== null && draft.value !== value) setDraft(null);
  }
  return {
    text: draft?.text ?? (focused ? plain : formatted),
    // It stays after the field is left, and goes with the value it is about.
    notice: notice !== null && notice.value === value ? notice.text : null,
    onFocus: () => setFocused(true),
    onPaste: () => {
      pasted.current = true;
    },
    onType: (text) => {
      const next = parse(text);
      setDraft({ text, value: next });
      // Typing follows the language; a pasted number may come from another.
      const explanation = pasted.current ? (explain?.(text) ?? null) : null;
      pasted.current = false;
      setNotice(explanation === null ? null : { text: explanation, value: next });
      onChange(next);
    },
    onBlur: () => {
      pasted.current = false;
      setFocused(false);
      setDraft(null);
    },
  };
}

/** {@link NumberDraftOptions.explain} for decimals, in the user's language. */
export function useDecimalExplanation(locale?: string): (text: string) => string | null {
  const { t } = useUiText();
  return (text) => {
    const reading = ambiguousDecimalInput(text, locale);
    if (reading === null) return null;
    const args = { text: text.trim(), value: parseDecimalInput(text, locale) ?? "" };
    return reading === "thousands"
      ? t("ui.number.read_as_whole", args)
      : t("ui.number.read_as_decimal", args);
  };
}
