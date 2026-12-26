import { englishCatalog, formatMessage, useI18nOptional } from "@justerp/engine";

export interface UiText {
  t: (key: string, args?: Record<string, unknown>) => string;
}

/**
 * Translations for shared components, which may render without an
 * `I18nProvider` (above a crashed provider, or in a module's isolated
 * tests): they fall back to the English source catalog.
 */
export function useUiText(): UiText {
  const i18n = useI18nOptional();
  if (i18n !== null) return { t: i18n.t };
  return {
    t: (key, args) => {
      const pattern = englishCatalog[key];
      if (pattern === undefined) return key;
      try {
        return formatMessage(pattern, "en", args);
      } catch {
        return pattern;
      }
    },
  };
}
