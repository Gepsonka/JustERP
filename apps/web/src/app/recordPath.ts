/** The page of one record. */
export function recordPath(entity: string, id: unknown): string {
  return `/app/${entity}/${encodeURIComponent(String(id))}`;
}
