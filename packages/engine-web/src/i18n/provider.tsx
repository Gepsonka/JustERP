/**
 * I18n React provider for the web shell (issue #254 §8): current
 * language, synchronous `t()`, catalog preloading per language, and
 * `dir`/`lang` on the document from day one (Arabic ships in wave 2,
 * but the layout must already be RTL-safe).
 *
 * The provider keeps rendering the previous language until the new
 * catalog arrives, so switching never flashes raw keys. Missing keys
 * render the key itself and warn once per key in development.
 */

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type JSX,
  type ReactNode,
} from "react";
import { loadMessages, type Catalog } from "./catalog.js";
import { formatMessage } from "./format.js";
import {
  DEFAULT_LANGUAGE,
  findLanguage,
  SUPPORTED_LANGUAGES,
  type Language,
} from "./registry.js";

export interface I18nContextValue {
  /** BCP-47 render language (`pt-BR`, `zh-Hans`, …). */
  language: string;
  /** Switch language; catalogs load before the UI swaps. */
  setLanguage: (language: string) => void;
  /** True while the first catalog loads. */
  ready: boolean;
  /** Synchronous translation over the loaded catalogs. */
  t: (key: string, args?: Record<string, unknown>) => string;
  /** Text direction for the current language. */
  direction: "ltr" | "rtl";
  /** Languages the switcher may offer (pseudo hidden in production). */
  languages: readonly Language[];
}

const I18nContext = createContext<I18nContextValue | null>(null);

const warnedKeys = new Set<string>();

function translateSync(
  messages: Catalog,
  fallbackMessages: Catalog,
  key: string,
  args: Record<string, unknown> | undefined,
  language: string,
): string {
  const pattern = messages[key] ?? fallbackMessages[key];
  if (pattern === undefined) {
    if (import.meta.env.DEV && !warnedKeys.has(key)) {
      warnedKeys.add(key);
      console.warn(`[i18n] missing key ${key}`);
    }
    return key;
  }
  try {
    return formatMessage(pattern, language, args);
  } catch {
    // A pattern that no longer parses renders its source text; the
    // pseudo-locale and `erp i18n check` catch it before it ships.
    return pattern;
  }
}

export interface I18nProviderProps {
  children: ReactNode;
  /** Initial language (the shell passes the resolved one). */
  initialLanguage?: string;
  /** Persist a language change (the shell writes it to the profile). */
  onLanguageChange?: (language: string) => void;
}

/** Provide translations to the shell; mount once at the app root. */
export function I18nProvider({
  children,
  initialLanguage = DEFAULT_LANGUAGE,
  onLanguageChange,
}: I18nProviderProps): JSX.Element {
  const [language, setLanguageState] = useState(initialLanguage);
  const [messages, setMessages] = useState<Catalog>({});
  const [englishMessages, setEnglishMessages] = useState<Catalog>({});
  const [ready, setReady] = useState(false);
  const requestId = useRef(0);
  const onLanguageChangeRef = useRef(onLanguageChange);
  onLanguageChangeRef.current = onLanguageChange;

  useEffect(() => {
    let cancelled = false;
    const current = (requestId.current += 1);
    void Promise.all([loadMessages(language), loadMessages(DEFAULT_LANGUAGE)]).then(
      ([next, english]) => {
        if (cancelled || requestId.current !== current) return;
        setMessages(next);
        setEnglishMessages(english);
        setReady(true);
      },
    );
    return () => {
      cancelled = true;
    };
  }, [language]);

  useEffect(() => {
    const entry = findLanguage(language);
    const direction = entry?.direction ?? "ltr";
    document.documentElement.dir = direction;
    document.documentElement.lang = language;
  }, [language]);

  const setLanguage = useCallback(
    (next: string) => {
      setLanguageState(next);
      onLanguageChangeRef.current?.(next);
    },
    [],
  );

  const t = useCallback(
    (key: string, args?: Record<string, unknown>) =>
      translateSync(messages, englishMessages, key, args, language),
    [messages, englishMessages, language],
  );

  const languages = useMemo(
    () =>
      import.meta.env.PROD
        ? SUPPORTED_LANGUAGES.filter((entry) => entry.pseudo !== true)
        : SUPPORTED_LANGUAGES,
    [],
  );

  const value = useMemo<I18nContextValue>(
    () => ({
      language,
      setLanguage,
      ready,
      t,
      direction: findLanguage(language)?.direction ?? "ltr",
      languages,
    }),
    [language, setLanguage, ready, t, languages],
  );

  return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>;
}

/** Translations in any shell component; must mount under `I18nProvider`. */
export function useI18n(): I18nContextValue {
  const value = useContext(I18nContext);
  if (value === null) throw new Error("useI18n must be used inside <I18nProvider>");
  return value;
}

/** Clear the once-per-key dev warnings (tests only). */
export function resetI18nWarnings(): void {
  warnedKeys.clear();
}
