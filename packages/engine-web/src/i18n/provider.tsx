/**
 * I18n React provider for the web shell (issue 254 §8): current
 * language, synchronous `t()`, catalog preloading per language, and
 * `dir`/`lang` on the document from day one (Arabic ships in wave 2,
 * but the layout must already be RTL-safe).
 *
 * The provider keeps rendering the previous language until the new
 * catalog arrives, so switching never flashes raw keys. Before the first
 * catalog has loaded, kernel texts are English. A module's texts show as
 * soon as they are in; while they are still on their way, `t()` gives
 * nothing and `ModuleTexts` holds the module's pages back, both without
 * showing a key (#614). Missing keys render the key itself and warn once
 * per key in development.
 */

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type JSX,
  type ReactNode,
} from "react";
import {
  englishCatalog,
  KERNEL_SOURCE,
  moduleCatalogs,
  startCatalogLoad,
  subscribeModuleCatalogs,
  type Catalog,
} from "./catalog.js";
import { formatMessage } from "./format.js";
import { DEFAULT_LANGUAGE, findLanguage, SUPPORTED_LANGUAGES, type Language } from "./registry.js";

export interface I18nContextValue {
  /** BCP-47 render language (`pt-BR`, `zh-Hans`, …). */
  language: string;
  /** Switch language; catalogs load before the UI swaps. */
  setLanguage: (language: string) => void;
  /** False while the first catalog loads. */
  ready: boolean;
  /**
   * Whether a module's pages may show: its texts are in, it has none, or it has been waited for
   * as long as `TEXTS_WAIT_LIMIT_MS`.
   */
  moduleReady: (module: string) => boolean;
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

/** How long a module's pages wait for its texts before they open without them. */
export const TEXTS_WAIT_LIMIT_MS = 5000;

/** What is on screen of the catalogs. */
interface Shown {
  texts: Catalog;
  /** Sources (the kernel, modules) whose texts are all in `texts`, in some language. */
  arrived: ReadonlySet<string>;
  /** Modules that have been waited for long enough. */
  waited: ReadonlySet<string>;
}

const I18nContext = createContext<I18nContextValue | null>(null);

const warnedKeys = new Set<string>();

function translateSync(
  messages: Catalog,
  extra: Catalog,
  key: string,
  args: Record<string, unknown> | undefined,
  language: string,
  onItsWay: (key: string) => boolean,
): string {
  // Tenant string overrides (issue 254 §4) win over every static catalog.
  // The bundled English kernel texts stand in until the catalogs have loaded.
  const pattern = findPattern(key, extra, messages, englishCatalog);
  if (pattern === undefined) {
    // Late is not missing: show nothing rather than a technical name.
    if (onItsWay(key)) return "";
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
  const [shown, setShown] = useState<Shown>(() => ({
    texts: initialMessages ?? {},
    arrived: new Set(),
    waited: new Set(),
  }));
  const [ready, setReady] = useState(initialMessages !== undefined);
  const catalogs = useSyncExternalStore(subscribeModuleCatalogs, moduleCatalogs);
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
    let late = false;
    const load = startCatalogLoad(language, [...catalogs.keys()], show);
    const timer = window.setTimeout(() => {
      late = true;
      show();
    }, TEXTS_WAIT_LIMIT_MS);
    void load.done.then(() => window.clearTimeout(timer));

    function show(): void {
      if (cancelled) return;
      const arrived = new Set(load.arrived);
      const complete = arrived.size === load.sources.length;
      if (complete || late) {
        const texts = load.texts();
        setShown((previous) => ({
          // Past the limit, what is still missing keeps what was there before.
          texts: complete ? texts : { ...previous.texts, ...texts },
          arrived: new Set([...previous.arrived, ...arrived]),
          waited: late
            ? new Set([...previous.waited, ...load.sources.filter((s) => s !== KERNEL_SOURCE)])
            : previous.waited,
        }));
        setReady(true);
        return;
      }
      // Only texts that are not on screen yet go in early: a language switch keeps showing the
      // previous one until all of the new one is there.
      setShown((previous) => {
        const first = new Set([...arrived].filter((source) => !previous.arrived.has(source)));
        if (first.size === 0) return previous;
        return {
          ...previous,
          texts: { ...previous.texts, ...load.texts(first) },
          arrived: new Set([...previous.arrived, ...first]),
        };
      });
    }

    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [language, initialMessages, catalogs]);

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

  const preloaded = initialMessages !== undefined;

  const t = useCallback(
    (key: string, args?: Record<string, unknown>) =>
      translateSync(shown.texts, extra, key, args, language, (missing) => {
        const module = missing.slice(0, missing.indexOf("."));
        // Past the limit a file that has not come counts as failed: the key shows, as a
        // control without any name can't be used at all.
        return (
          !preloaded &&
          catalogs.has(module) &&
          !shown.arrived.has(module) &&
          !shown.waited.has(module)
        );
      }),
    [shown, extra, language, preloaded, catalogs],
  );

  const moduleReady = useCallback(
    (module: string) =>
      preloaded || !catalogs.has(module) || shown.arrived.has(module) || shown.waited.has(module),
    [shown, preloaded, catalogs],
  );

  const roleLabel = useCallback(
    (name: string) => findPattern(`roles.${name}`, extra, shown.texts) ?? name,
    [shown, extra],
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
      moduleReady,
      t,
      roleLabel,
      direction: findLanguage(language)?.direction ?? "ltr",
      languages,
    }),
    [language, setLanguage, ready, moduleReady, t, roleLabel, languages],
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

export interface ModuleTextsProps {
  /** The module that owns `children`; `undefined` waits for nothing. */
  module: string | undefined;
  /** Shown while the module's texts are on their way. */
  fallback?: ReactNode;
  children: ReactNode;
}

/**
 * Hold back what a module puts on screen until its texts are there, so nobody sees or hears a
 * technical name (#614). The wait ends after `TEXTS_WAIT_LIMIT_MS` at the latest; from then on a
 * text that has not come shows its key.
 */
export function ModuleTexts({ module, fallback = null, children }: ModuleTextsProps): JSX.Element {
  const i18n = useContext(I18nContext);
  const waiting = module !== undefined && i18n !== null && !i18n.moduleReady(module);
  return <>{waiting ? fallback : children}</>;
}

/** Clear the once-per-key dev warnings (tests only). */
export function resetI18nWarnings(): void {
  warnedKeys.clear();
}
