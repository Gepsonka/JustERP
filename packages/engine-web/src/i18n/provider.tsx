/**
 * I18n React provider for the web shell (issue 254 §8): current
 * language, synchronous `t()`, catalog preloading per language, and
 * `dir`/`lang` on the document from day one (Arabic ships in wave 2,
 * but the layout must already be RTL-safe).
 *
 * The provider keeps rendering the previous language until the new
 * catalog arrives, so switching never flashes raw keys. Before the first
 * catalog has loaded, kernel texts are English. Missing keys render the
 * key itself and warn once per key in development.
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
import { useTimeZone } from "../moments.js";
import { englishCatalog, loadMessages, type Catalog } from "./catalog.js";
import { formatMessage } from "./format.js";
import { DEFAULT_LANGUAGE, findLanguage, SUPPORTED_LANGUAGES, type Language } from "./registry.js";

export interface I18nContextValue {
  /** BCP-47 render language (`pt-BR`, `zh-Hans`, …). */
  language: string;
  /** Switch language; catalogs load before the UI swaps. */
  setLanguage: (language: string) => void;
  /** True while the first catalog loads. */
  ready: boolean;
  /** Synchronous translation over the loaded catalogs. */
  t: (key: string, args?: Record<string, unknown>) => string;
  /**
   * A role's name for people. The name itself is stored and compared. The
   * kernel and the server (`extra`) have texts for the roles that come with
   * the app; one that a company added stays as typed.
   */
  roleLabel: (name: string) => string;
  /** Text direction for the current language. */
  direction: "ltr" | "rtl";
  /** Languages the switcher may offer (pseudo hidden in production). */
  languages: readonly Language[];
}

function findPattern(key: string, ...catalogs: Catalog[]): string | undefined {
  return catalogs.find((catalog) => catalog[key] !== undefined)?.[key];
}

const I18nContext = createContext<I18nContextValue | null>(null);

const warnedKeys = new Set<string>();

function translateSync(
  messages: Catalog,
  fallbackMessages: Catalog,
  extra: Catalog,
  key: string,
  args: Record<string, unknown> | undefined,
  language: string,
): string {
  // Tenant string overrides (issue 254 §4) win over every static catalog.
  // The bundled English kernel texts stand in until the catalogs have loaded.
  const pattern = findPattern(key, extra, messages, fallbackMessages, englishCatalog);
  if (pattern === undefined) {
    if (isDevBuild() && !warnedKeys.has(key)) {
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
  /**
   * Tenant string overrides for the current language (from
   * `GET /api/v1/meta/strings`); they win over every static catalog.
   * Pass `{}` when unsigned-in or offline.
   */
  extra?: Catalog;
  /**
   * Preloaded messages (tests only): skips the async catalog load so
   * assertions run deterministically. Production always lazy-loads.
   */
  initialMessages?: Catalog;
  /** Persist a language change (the shell writes it to the profile). */
  onLanguageChange?: (language: string) => void;
}

/**
 * Dev-build flag that is safe where `import.meta.env` does not exist: this package is also built by
 * esbuild into the shared modules that runtime-loaded bundles import (issue 67), and there
 * `import.meta.env` is undefined, so reading `.DEV` from it directly would throw.
 */
function isDevBuild(): boolean {
  return (import.meta as { env?: { DEV?: boolean } }).env?.DEV === true;
}

/** Provide translations to the shell; mount once at the app root. */
export function I18nProvider({
  children,
  initialLanguage = DEFAULT_LANGUAGE,
  extra = {},
  initialMessages,
  onLanguageChange,
}: I18nProviderProps): JSX.Element {
  const [language, setLanguageState] = useState(initialLanguage);
  const [messages, setMessages] = useState<Catalog>(initialMessages ?? {});
  const [englishMessages, setEnglishMessages] = useState<Catalog>(initialMessages ?? {});
  const [ready, setReady] = useState(initialMessages !== undefined);
  const requestId = useRef(0);
  const onLanguageChangeRef = useRef(onLanguageChange);
  // eslint-disable-next-line react-hooks/refs -- pre-existing ref read during render; moving it into state changes re-render timing
  onLanguageChangeRef.current = onLanguageChange;

  // The shell resolves the server language after sign-in (profile, tenant
  // default, Accept-Language). That prop change must swap the provider's
  // catalog too, not only the shell's local state.
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- pre-existing state sync from loaded data; deriving it during render changes when the draft resets
    if (initialLanguage !== language) setLanguageState(initialLanguage);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- prop sync only
  }, [initialLanguage]);

  useEffect(() => {
    if (initialMessages !== undefined) return;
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
  }, [language, initialMessages]);

  useEffect(() => {
    const entry = findLanguage(language);
    const direction = entry?.direction ?? "ltr";
    document.documentElement.dir = direction;
    document.documentElement.lang = language;
  }, [language]);

  const setLanguage = useCallback((next: string) => {
    setLanguageState(next);
    onLanguageChangeRef.current?.(next);
  }, []);

  const zone = useTimeZone();
  const t = useCallback(
    (key: string, args?: Record<string, unknown>) =>
      translateSync(messages, englishMessages, extra, key, args, language),
    // Texts hold times, and what is made with them is made anew in another zone.
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `formatMessage` reads the zone itself
    [messages, englishMessages, extra, language, zone],
  );

  const roleLabel = useCallback(
    (name: string) => findPattern(`roles.${name}`, extra, messages) ?? name,
    [messages, extra],
  );

  const languages = useMemo(
    () =>
      !isDevBuild()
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
      roleLabel,
      direction: findLanguage(language)?.direction ?? "ltr",
      languages,
    }),
    [language, setLanguage, ready, t, roleLabel, languages],
  );

  return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>;
}

/** Translations in any shell component; must mount under `I18nProvider`. */
export function useI18n(): I18nContextValue {
  const value = useContext(I18nContext);
  if (value === null) throw new Error("useI18n must be used inside <I18nProvider>");
  return value;
}

/**
 * Translations when a provider may not exist (library fallbacks rendered
 * above the provider after a root crash). Returns `null` instead of
 * throwing; callers fall back to the static English source catalog.
 */
export function useI18nOptional(): I18nContextValue | null {
  return useContext(I18nContext);
}

/** Clear the once-per-key dev warnings (tests only). */
export function resetI18nWarnings(): void {
  warnedKeys.clear();
}
