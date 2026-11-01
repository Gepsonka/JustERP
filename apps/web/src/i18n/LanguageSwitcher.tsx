/**
 * Language switcher (issue 254 §8): shared by the sign-in page and the
 * profile page, persisted per user through the profile API.
 *
 * Options come from the kernel registry (endonym + English name); pseudo
 * locales stay hidden in production builds. The switch itself is instant
 * (catalogs lazy-load per language); persistence failures keep the local
 * choice and reconcile on the next sign-in.
 */
import type { JSX } from "react";
import { useI18n } from "@justerp/engine";
import { Label } from "@justerp/ui";

interface LanguageSwitcherProps {
  /** Form control id (the label points at it). */
  id?: string;
  /** Catalog key for the label (sign-in and profile differ). */
  labelKey?: string;
}

/** Dropdown of supported languages bound to the shell language. */
export function LanguageSwitcher({
  id = "language-switcher",
  labelKey = "auth.sign_in.language",
}: LanguageSwitcherProps): JSX.Element {
  const { language, setLanguage, languages, t } = useI18n();
  return (
    <div className="flex flex-col gap-1">
      <Label htmlFor={id}>{t(labelKey)}</Label>
      <select
        id={id}
        value={language}
        onChange={(event) => setLanguage(event.target.value)}
        className="rounded-md border border-input bg-background px-3 py-2 text-sm text-foreground"
      >
        {languages.map((entry) => (
          <option key={entry.code} value={entry.code}>
            {entry.name} — {entry.englishName}
          </option>
        ))}
      </select>
    </div>
  );
}
