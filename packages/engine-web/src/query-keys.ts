export const resourceKeys = {
  all: ["resource"] as const,
  entity: (entity: string) => [...resourceKeys.all, entity] as const,
  lists: (entity: string) => [...resourceKeys.entity(entity), "list"] as const,
  list: (entity: string, params: Record<string, unknown>) =>
    [...resourceKeys.lists(entity), params] as const,
  detail: (entity: string, id: string) => [...resourceKeys.entity(entity), "detail", id] as const,
};

/** Shell navigation cache key (`GET /api/v1/meta/navigation`). */
export const navigationKeys = {
  all: ["navigation"] as const,
};

/** Compiled metadata cache keys (`GET /api/v1/meta/{entity}`). */
export const metaKeys = {
  all: ["meta"] as const,
  entity: (entity: string) => [...metaKeys.all, entity] as const,
  detail: (entity: string) => [...metaKeys.entity(entity), "detail"] as const,
  view: (entity: string, viewType: string) =>
    [...metaKeys.entity(entity), "view", viewType] as const,
};

/** Link autocomplete cache keys (`GET /api/v1/resource/{entity}/search`). */
export const linkKeys = {
  all: ["link"] as const,
  search: (entity: string, query: string) => [...linkKeys.all, entity, "search", query] as const,
};
