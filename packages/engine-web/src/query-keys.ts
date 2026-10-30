export const resourceKeys = {
  all: ["resource"] as const,
  entity: (entity: string) => [...resourceKeys.all, entity] as const,
  lists: (entity: string) => [...resourceKeys.entity(entity), "list"] as const,
  list: (entity: string, params: Record<string, unknown>) =>
    [...resourceKeys.lists(entity), params] as const,
  detail: (entity: string, id: string) => [...resourceKeys.entity(entity), "detail", id] as const,
};
