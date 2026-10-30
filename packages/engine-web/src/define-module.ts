export interface FrontendModule {
  name: string;
  widgets?: Record<string, unknown>;
  actions?: unknown[];
  navigation?: { section: string; label: string; path: string }[];
  routes?: unknown[];
}

export function defineFrontendModule(mod: FrontendModule): FrontendModule {
  return mod;
}
