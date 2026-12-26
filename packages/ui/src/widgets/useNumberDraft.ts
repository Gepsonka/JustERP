import { useState } from "react";

export interface NumberDraft {
  /** Text for the input: what is being typed, the plain value, or the formatted one. */
  text: string;
  onFocus: () => void;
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
  onChange,
}: NumberDraftOptions<TValue>): NumberDraft {
  const [focused, setFocused] = useState(false);
  const [draft, setDraft] = useState<{ text: string; value: TValue } | null>(null);
  const [seen, setSeen] = useState(value);
  if (value !== seen) {
    setSeen(value);
    if (draft !== null && draft.value !== value) setDraft(null);
  }
  return {
    text: draft?.text ?? (focused ? plain : formatted),
    onFocus: () => setFocused(true),
    onType: (text) => {
      const next = parse(text);
      setDraft({ text, value: next });
      onChange(next);
    },
    onBlur: () => {
      setFocused(false);
      setDraft(null);
    },
  };
}
