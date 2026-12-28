export const resourceKeys = {
  all: ["resource"] as const,
  entity: (entity: string) => [...resourceKeys.all, entity] as const,
  lists: (entity: string) => [...resourceKeys.entity(entity), "list"] as const,
  list: (entity: string, params: Record<string, unknown>) =>
    [...resourceKeys.lists(entity), params] as const,
  detail: (entity: string, id: string) => [...resourceKeys.entity(entity), "detail", id] as const,
  /** Below the record, so that whatever refreshes it asks for the rights again. */
  rights: (entity: string, id: string) => [...resourceKeys.detail(entity, id), "rights"] as const,
  aggregate: (entity: string, params: Record<string, unknown>) =>
    [...resourceKeys.entity(entity), "aggregate", params] as const,
};

/** Shell navigation cache key (`GET /api/v1/meta/navigation`). */
export const navigationKeys = {
  all: ["navigation"] as const,
  /** One cache per render language: labels come from the server. */
  forLanguage: (language: string) => [...navigationKeys.all, "language", language] as const,
};

/** Compiled metadata cache keys (`GET /api/v1/meta/{entity}`). */
export const metaKeys = {
  all: ["meta"] as const,
  entity: (entity: string) => [...metaKeys.all, entity] as const,
  detail: (entity: string, language: string) =>
    [...metaKeys.entity(entity), "detail", "language", language] as const,
  view: (entity: string, viewType: string, language: string) =>
    [...metaKeys.entity(entity), "view", viewType, "language", language] as const,
};

/** Singleton settings document cache keys (`GET /api/v1/settings/{entity}`, #180). */
export const settingsKeys = {
  all: ["settings"] as const,
  document: (entity: string) => [...settingsKeys.all, entity] as const,
};

/** Link autocomplete cache keys (`GET /api/v1/resource/{entity}/search`). */
export const linkKeys = {
  all: ["link"] as const,
  search: (entity: string, query: string) => [...linkKeys.all, entity, "search", query] as const,
};

/** Activity panel cache keys (issue 168: timeline, comments, mentionable). */
export const activityKeys = {
  all: ["activity"] as const,
  timeline: (entity: string, id: string) => [...activityKeys.all, entity, id, "timeline"] as const,
  comments: (entity: string, id: string) => [...activityKeys.all, entity, id, "comments"] as const,
  mentionable: (entity: string, id: string, query: string) =>
    [...activityKeys.all, entity, id, "mentionable", query] as const,
};

/** Role and access cache keys (`GET /api/v1/access/*`, issue #92). */
export const accessKeys = {
  all: ["access"] as const,
  users: (query: string) => [...accessKeys.all, "users", query] as const,
  roles: () => [...accessKeys.all, "roles"] as const,
  roleProfiles: () => [...accessKeys.all, "role-profiles"] as const,
  roleProfile: (id: string) => [...accessKeys.roleProfiles(), id] as const,
  moduleProfiles: () => [...accessKeys.all, "module-profiles"] as const,
  moduleProfile: (id: string) => [...accessKeys.moduleProfiles(), id] as const,
  userPermissions: (userId: string | null) =>
    [...accessKeys.all, "user-permissions", userId ?? "all"] as const,
  serviceAccounts: () => [...accessKeys.all, "service-accounts"] as const,
  serviceAccountRecordTypes: () => [...accessKeys.all, "service-account-record-types"] as const,
  matrix: (entity: string) => [...accessKeys.all, "matrix", entity] as const,
  shares: (entity: string, documentId: string) =>
    [...accessKeys.all, "shares", entity, documentId] as const,
  /** Whether the caller holds the `share` right (boolean, not the list). */
  shareRight: (entity: string, documentId: string) =>
    [...accessKeys.all, "share-right", entity, documentId] as const,
};

/** Apps catalog cache keys (`GET /api/v1/modules`, issue #84). */
export const moduleKeys = {
  all: ["modules"] as const,
  list: () => [...moduleKeys.all, "list"] as const,
  detail: (name: string) => [...moduleKeys.all, "detail", name] as const,
};

/** Feature verdict cache keys (`GET /api/v1/meta/features`, §9.12). */
export const featureKeys = {
  all: ["features"] as const,
};

/** Runtime frontend module cache keys (`GET /api/v1/meta/frontend-modules`, §17.5). */
export const frontendModulesKeys = {
  all: ["frontend-modules"] as const,
};
