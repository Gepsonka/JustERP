/**
 * Shell i18n glue (issue 254 §8): resolves the initial language, mounts
 * the kernel `I18nProvider`, reconciles with the server, and persists the
 * choice per user.
 *
 * Pre-auth the cached choice paints instantly (`localStorage`, then the
 * browser language); after sign-in the server wins (`GET
 * /api/v1/meta/languages` → `current`: profile, tenant default,
 * Accept-Language, English). Tenant string overrides
 * (`GET /api/v1/meta/strings`) layer over the static catalogs. A failed
 * request keeps the local language — the switcher must never break the
 * shell, like the theme toggle (issue 109).
 */
import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";
import type { JSX, ReactNode } from "react";
import {
  canonicalTag,
  DEFAULT_LANGUAGE,
  I18nProvider,
  negotiateLanguage,
  parseAcceptLanguage,
  type Catalog,
} from "@justerp/engine";
import { getApi, setApiLanguage } from "../app/api.js";
import "./kernelCatalogs.js";
import { useAuth } from "../app/auth.js";

const STORAGE_KEY = "justerp-language";

/** Stored choice, if it names a language we can render. */
function storedLanguage(): string | null {
  try {
    const stored = window.localStorage.getItem(STORAGE_KEY);
    return stored === null || stored === "" ? null : stored;
  } catch {
    return null;
  }
}

/** Tenant string merge, defensive (hermetic e2e stubs answer `/strings` with metadata). */
function mergeOf(payload: unknown): Catalog {
  if (payload !== null && typeof payload === "object" && "strings" in payload) {
    const strings = (payload as { strings?: unknown }).strings;
    if (strings !== null && typeof strings === "object") return strings as Catalog;
  }
  return {};
}

/** Persist the choice for the next paint (never throws). */
function storeLanguage(language: string): void {
  try {
    window.localStorage.setItem(STORAGE_KEY, language);
  } catch {
    // Private browsing: the session choice still applies.
  }
}

/** Best pre-auth guess: stored choice, then the browser language. */
export function initialLanguage(): string {
  const stored = storedLanguage();
  if (stored !== null) return canonicalTag(stored);
  try {
    const browser = window.navigator.language ?? "";
    if (browser !== "") return negotiateLanguage([browser], null);
  } catch {
    // Non-browser runtimes (tests) fall through to English.
  }
  return DEFAULT_LANGUAGE;
}

interface I18nSetupProps {
  children: ReactNode;
}

/** Mount once at the app root, above the router. */
export function I18nSetup({ children }: I18nSetupProps): JSX.Element {
  const { status } = useAuth();
  const queryClient = useQueryClient();
  const [language, setLanguage] = useState<string>(() => initialLanguage());
  const [extra, setExtra] = useState<Catalog>({});
  const requestId = useRef(0);

  // Every API call carries the render language, so metadata labels and
  // problem details follow the user's choice even behind a different
  // browser locale (issue #64).
  useEffect(() => {
    setApiLanguage(language);
    // Labels are part of the server response: a live switch must refetch
    // compiled metadata and navigation, not just swap static strings.
    void queryClient.invalidateQueries({ queryKey: ["meta"] });
    void queryClient.invalidateQueries({ queryKey: ["navigation"] });
  }, [language, queryClient]);

  // After sign-in the server resolution wins (profile, tenant default,
  // Accept-Language, English); tenant string overrides layer over the
  // static catalogs. Unsigned-in (or offline) keeps the local guess.
  // Malformed payloads never clobber the local language (hermetic e2e
  // stubs answer every `/meta/**` route with metadata shapes).
  useEffect(() => {
    if (status !== "signed-in") return;
    let cancelled = false;
    const current = (requestId.current += 1);
    const api = getApi();
    void api
      .getLanguages()
      .then(async (list) => {
        if (cancelled || requestId.current !== current) return;
        const resolved = typeof list.current === "string" ? list.current : "";
        if (resolved !== "" && resolved !== language) {
          setLanguage(resolved);
          storeLanguage(resolved);
        }
        const stringsLanguage = resolved !== "" ? resolved : language;
        try {
          const strings = await api.getStrings(stringsLanguage);
          if (!cancelled && requestId.current === current) setExtra(mergeOf(strings));
        } catch {
          if (!cancelled && requestId.current === current) setExtra({});
        }
      })
      .catch(() => {
        // Offline: the cached (or guessed) language stays in place.
      });
    return () => {
      cancelled = true;
    };
  }, [status, language]);

  const onLanguageChange = useCallback((next: string) => {
    setApiLanguage(next);
    setLanguage(next);
    storeLanguage(next);
    setExtra({});
    // Persist per user when signed in; the sign-in page switcher only
    // caches locally until the profile exists.
    void getApi()
      .updateProfile({ language: next })
      .then(async () => {
        try {
          const strings = await getApi().getStrings(next);
          setExtra(mergeOf(strings));
        } catch {
          setExtra({});
        }
      })
      .catch(() => {
        // Offline: the local choice still applies; the server
        // reconciles on the next sign-in.
      });
  }, []);

  return (
    <I18nProvider initialLanguage={language} extra={extra} onLanguageChange={onLanguageChange}>
      {children}
    </I18nProvider>
  );
}

/** Parse the browser language list the way the registry does (tests). */
export function browserLanguages(): string[] {
  try {
    return parseAcceptLanguage(window.navigator.languages?.join(",") ?? "");
  } catch {
    return [];
  }
}
