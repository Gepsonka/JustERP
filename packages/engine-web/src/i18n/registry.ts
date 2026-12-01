/**
 * Language registry mirror (issue 254 §1): the kernel's supported
 * languages, shared with the Python registry
 * (`packages/erp-core/src/erp_core/i18n/registry.py`). The backend stays
 * authoritative for negotiation; this mirror lets the shell render the
 * switcher and set `dir` before any API call resolves. Adding a language
 * is files plus one entry here and one there — no other code change.
 */

export interface Language {
  code: string;
  /** Name in its own language (shown in the switcher). */
  name: string;
  /** English name (shown next to the endonym in admin lists). */
  englishName: string;
  direction: "ltr" | "rtl";
  beta?: boolean;
  /** Test-only locales; hidden from the switcher in production builds. */
  pseudo?: boolean;
}

export const DEFAULT_LANGUAGE = "en";

/** Wave-1 languages plus the two pseudo-locales (mirrors the Python registry). */
export const SUPPORTED_LANGUAGES: readonly Language[] = [
  { code: "en", name: "English", englishName: "English", direction: "ltr" },
  { code: "es", name: "español", englishName: "Spanish", direction: "ltr" },
  { code: "fr", name: "français", englishName: "French", direction: "ltr" },
  { code: "de", name: "Deutsch", englishName: "German", direction: "ltr" },
  {
    code: "hu",
    name: "magyar",
    englishName: "Hungarian",
    direction: "ltr",
    beta: true,
  },
  {
    code: "pt-BR",
    name: "Português (Brasil)",
    englishName: "Portuguese (Brazil)",
    direction: "ltr",
  },
  { code: "zh-Hans", name: "简体中文", englishName: "Chinese (Simplified)", direction: "ltr" },
  { code: "ja", name: "日本語", englishName: "Japanese", direction: "ltr" },
  {
    code: "en-XA",
    name: "Ėƞɠlïšĥ (pšèûďö)",
    englishName: "Pseudo (accented, expanded)",
    direction: "ltr",
    pseudo: true,
  },
  {
    code: "ar-XB",
    name: "‮ⴷⵄ𐌀ⵔⴷⵄ (pšèûďö RTL)",
    englishName: "Pseudo (right-to-left)",
    direction: "rtl",
    pseudo: true,
  },
];

const BY_CODE: ReadonlyMap<string, Language> = new Map(
  SUPPORTED_LANGUAGES.map((entry) => [entry.code, entry]),
);

export function findLanguage(code: string | null | undefined): Language | undefined {
  if (code === null || code === undefined || code === "") return undefined;
  return BY_CODE.get(canonicalTag(code));
}

/** Canonicalize a BCP-47 tag (`pt-br` → `pt-BR`, `zh_hans` → `zh-Hans`). */
export function canonicalTag(tag: string): string {
  const cleaned = tag.trim().replace(/_/g, "-");
  const parts = cleaned.split("-");
  if (parts.length === 0 || parts[0] === "") return cleaned;
  const out = [String(parts[0]).toLowerCase()];
  for (const part of parts.slice(1)) {
    // eslint-disable-next-line @typescript-eslint/no-non-null-assertion -- index is in bounds (loop bound or a successful regex match)
    if (/^[a-zA-Z]{4}$/.test(part)) out.push(part[0]!.toUpperCase() + part.slice(1).toLowerCase());
    else if (/^[a-zA-Z]{2}$/.test(part)) out.push(part.toUpperCase());
    else out.push(part);
  }
  return out.join("-");
}

/** Fallback chain: full tag, base language, English (`pt-BR` → `pt` → `en`). */
export function fallbackChain(tag: string | null | undefined): string[] {
  if (tag === null || tag === undefined || tag === "") return [DEFAULT_LANGUAGE];
  const canonical = canonicalTag(tag);
  const chain = [canonical];
  const dash = canonical.indexOf("-");
  if (dash > 0) {
    const base = canonical.slice(0, dash);
    if (base !== "" && !chain.includes(base)) chain.push(base);
  }
  if (!chain.includes(DEFAULT_LANGUAGE)) chain.push(DEFAULT_LANGUAGE);
  return chain;
}

/** Parse an `Accept-Language` header into canonical tags by quality. */
export function parseAcceptLanguage(header: string | null | undefined): string[] {
  if (header === null || header === undefined || header === "") return [];
  const scored: { quality: number; index: number; tag: string }[] = [];
  header.split(",").forEach((item, index) => {
    const piece = item.trim();
    if (piece === "" || piece === "*") return;
    const [rawTag, ...params] = piece.split(";");
    const tag = rawTag?.trim() ?? "";
    if (tag === "") return;
    let quality = 1;
    for (const param of params) {
      const [rawName, rawValue] = param.split("=");
      if ((rawName ?? "").trim().toLowerCase() === "q") {
        const parsed = Number(rawValue);
        quality = Number.isNaN(parsed) ? 0 : parsed;
        break;
      }
    }
    if (quality <= 0) return;
    scored.push({ quality, index, tag: canonicalTag(tag) });
  });
  scored.sort((a, b) => b.quality - a.quality || a.index - b.index);
  return scored.map((entry) => entry.tag);
}

/** Effective allowed list: the tenant's list, or every real language. */
export function allowedLanguages(configured: readonly string[] | null | undefined): string[] {
  if (configured === null || configured === undefined || configured.length === 0) {
    return SUPPORTED_LANGUAGES.filter((entry) => entry.pseudo !== true).map((entry) => entry.code);
  }
  const canonical = configured.map((code) => canonicalTag(code)).filter((code) => code !== "");
  const known = canonical.filter((code) => BY_CODE.has(code));
  if (!known.includes(DEFAULT_LANGUAGE)) known.push(DEFAULT_LANGUAGE);
  return known.length > 0 ? known : [DEFAULT_LANGUAGE];
}

/**
 * Pick the first preferred language whose fallback chain is allowed.
 * The English tail of every chain resolves only after every preference
 * was tried, so a tenant default is never shadowed by an earlier
 * preference's English fallback.
 */
export function negotiateLanguage(
  preferences: readonly string[] | null | undefined,
  allowed?: readonly string[] | null,
): string {
  const allowedList = allowedLanguages(allowed ?? null);
  const configured = new Set((allowed ?? []).map((code) => canonicalTag(code)));
  const usable = (candidate: string): boolean => {
    if (!allowedList.includes(candidate)) return false;
    const entry = BY_CODE.get(candidate);
    if (entry === undefined) return false;
    if (entry.pseudo === true && !configured.has(candidate)) return false;
    return true;
  };
  const cleaned = (preferences ?? []).filter((p) => p.trim() !== "").map((p) => canonicalTag(p));
  for (const preference of cleaned) {
    for (const candidate of fallbackChain(preference)) {
      // Deferred tails: an English fallback appended to another language
      // must not shadow a later preference — but an explicitly preferred
      // English still wins immediately.
      if (candidate === DEFAULT_LANGUAGE && preference !== DEFAULT_LANGUAGE) continue;
      if (usable(candidate)) return candidate;
    }
  }
  if (usable(DEFAULT_LANGUAGE)) return DEFAULT_LANGUAGE;
  for (const candidate of allowedList) {
    if (usable(candidate)) return candidate;
  }
  return DEFAULT_LANGUAGE;
}

/** Resolve the render language (mirrors the Python `resolve_language`). */
export function resolveLanguage(options?: {
  userLanguage?: string | null;
  tenantDefault?: string | null;
  allowed?: readonly string[] | null;
  acceptLanguage?: string | null;
}): string {
  return negotiateLanguage(
    [
      options?.userLanguage ?? "",
      options?.tenantDefault ?? "",
      ...parseAcceptLanguage(options?.acceptLanguage ?? null),
    ],
    options?.allowed ?? null,
  );
}
