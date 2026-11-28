/**
 * Registry parity tests (issue #254 §1): the TypeScript mirror resolves
 * exactly like the Python registry (same order, same base-language
 * fallback, same English-tail deferral), and every non-pseudo registry
 * entry has a kernel catalog file with the full English key set.
 */
import { describe, expect, it } from "vitest";
import { loadMessages } from "../src/i18n/catalog.js";
import {
  allowedLanguages,
  canonicalTag,
  fallbackChain,
  findLanguage,
  negotiateLanguage,
  parseAcceptLanguage,
  resolveLanguage,
  SUPPORTED_LANGUAGES,
} from "../src/i18n/registry.js";

describe("language registry", () => {
  it("lists the wave-1 languages plus the two pseudo-locales", () => {
    expect(SUPPORTED_LANGUAGES.filter((e) => !e.pseudo).map((e) => e.code)).toEqual([
      "en",
      "es",
      "fr",
      "de",
      "hu",
      "pt-BR",
      "zh-Hans",
      "ja",
    ]);
    expect(SUPPORTED_LANGUAGES.find((e) => e.code === "ar-XB")?.direction).toBe("rtl");
  });

  it("canonicalizes BCP-47 tags", () => {
    expect(canonicalTag("pt-br")).toBe("pt-BR");
    expect(canonicalTag("zh_hans")).toBe("zh-Hans");
    expect(canonicalTag("de-AT")).toBe("de-AT");
  });

  it("falls back from region to base to English", () => {
    expect(fallbackChain("pt-BR")).toEqual(["pt-BR", "pt", "en"]);
    expect(fallbackChain("de-AT")).toEqual(["de-AT", "de", "en"]);
    expect(fallbackChain("")).toEqual(["en"]);
  });

  it("parses Accept-Language by quality and skips garbage", () => {
    expect(parseAcceptLanguage("de-AT,de;q=0.9,en;q=0.5")).toEqual(["de-AT", "de", "en"]);
    expect(parseAcceptLanguage("*, fr")).toEqual(["fr"]);
    expect(parseAcceptLanguage(null)).toEqual([]);
  });

  it("negotiates with base fallback and a deferred English tail", () => {
    expect(negotiateLanguage(["de-AT"], ["de", "en"])).toBe("de");
    expect(negotiateLanguage(["ja", "fr"], ["fr", "en"])).toBe("fr");
    expect(negotiateLanguage(["en", "fr"], ["fr", "en"])).toBe("en");
    expect(negotiateLanguage(["xx"], ["de", "en"])).toBe("en");
  });

  it("keeps pseudo-locales out unless explicitly allowed", () => {
    expect(negotiateLanguage(["en-XA"], null)).toBe("en");
    expect(negotiateLanguage(["en-XA"], ["en-XA", "en"])).toBe("en-XA");
  });

  it("resolves user, tenant default, Accept-Language, then English", () => {
    expect(resolveLanguage({ userLanguage: "de", tenantDefault: "fr" })).toBe("de");
    expect(resolveLanguage({ userLanguage: "ja", tenantDefault: "fr", allowed: ["fr"] })).toBe(
      "fr",
    );
    expect(resolveLanguage({ acceptLanguage: "de-DE,de;q=0.9" })).toBe("de");
    expect(resolveLanguage({})).toBe("en");
  });

  it("appends English to custom allowed lists and finds entries", () => {
    expect(allowedLanguages(["de"])).toEqual(["de", "en"]);
    expect(findLanguage("ja")?.name).toBe("日本語");
  });
});

describe("kernel catalog coverage", () => {
  it("ships every English key in every wave-1 language", async () => {
    const english = await loadMessages("en");
    const keys = Object.keys(english).filter((k) => k !== "_meta");
    expect(keys.length).toBeGreaterThan(50);
    for (const entry of SUPPORTED_LANGUAGES.filter((e) => !e.pseudo)) {
      const messages = await loadMessages(entry.code);
      for (const key of keys) {
        expect(messages[key], `${entry.code} missing ${key}`).toBeDefined();
      }
    }
  });

  it("marks no module names in kernel keys", async () => {
    const english = await loadMessages("en");
    for (const key of Object.keys(english)) {
      expect(key.startsWith("crm.")).toBe(false);
    }
  });
});
