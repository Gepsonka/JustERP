/**
 * Kernel i18n for frontend modules (issue 254): the language registry,
 * message formatting, catalog loading and the React provider. Module
 * frontends import from `@justerp/engine` (never from app paths) and
 * register their catalogs through `defineFrontendModule({ i18n })`.
 */

export type { Language } from "./registry.js";
export {
  allowedLanguages,
  canonicalTag,
  DEFAULT_LANGUAGE,
  fallbackChain,
  findLanguage,
  negotiateLanguage,
  parseAcceptLanguage,
  resolveLanguage,
  SUPPORTED_LANGUAGES,
} from "./registry.js";
export {
  formatCurrency,
  formatDate,
  formatDateTime,
  formatInteger,
  formatList,
  formatMessage,
  formatNumber,
  formatPercent,
  formatRelativeTime,
  formatTime,
  firstWeekday,
} from "./format.js";
export type { Catalog, CatalogLoader } from "./catalog.js";
export {
  englishCatalog,
  kernelText,
  loadMessages,
  registerKernelCatalogs,
  registerModuleCatalogs,
  registeredModules,
  resetModuleCatalogs,
} from "./catalog.js";
export {
  I18nProvider,
  ModuleTexts,
  resetI18nWarnings,
  TEXTS_WAIT_LIMIT_MS,
  useI18n,
  useI18nOptional,
} from "./provider.js";
export type { I18nContextValue, I18nProviderProps, ModuleTextsProps } from "./provider.js";
