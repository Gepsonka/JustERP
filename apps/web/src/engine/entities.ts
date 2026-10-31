/**
 * Temporary entity list for the v0 shell sidebar.
 *
 * Ticket #40 ships the real navigation endpoint and app shell; until then
 * this single list is the only place that names entities. Nothing else in
 * the app may hard-code an entity key.
 */
export const TEMP_ENTITY_LIST: readonly string[] = ["test.Customer", "core.Company"];
