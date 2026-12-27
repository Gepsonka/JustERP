import type { CompiledView, EntityMeta, TenantMembership } from "@justerp/engine";
import { http, HttpResponse, type HttpHandler } from "msw";
import { noContent } from "./noContent.js";

export interface FakeBackendOptions {
  meta: EntityMeta;
  formView?: CompiledView;
  listView?: CompiledView;
  kanbanView?: CompiledView;
  calendarView?: CompiledView;
  records?: Record<string, unknown>[];
  etag?: string;
  /** `enabled_modules` of the navigation answer (omitted by default). */
  enabledModules?: string[];
  /** Sidebar entries for `GET /meta/navigation` (defaults to one per entity). */
  navigation?: {
    section: string;
    label: string;
    path: string;
    icon?: string;
    singleton?: boolean;
  }[];
  /** Memberships for `GET /session/tenants` (defaults to two tenants). */
  tenants?: TenantMembership[];
  /**
   * Singleton settings document backing `GET/PATCH /api/v1/settings/{entity}`
   * (issue #180). Registered only when present, so record-entity fixtures
   * stay untouched. `conflictOnce` makes the next PATCH answer 409 after
   * applying a server-side change, mirroring the crud e2e helper.
   */
  settings?: { record: Record<string, unknown>; conflictOnce?: boolean };
}

interface Condition {
  field?: string;
  op?: string;
  value?: unknown;
  include_self?: boolean;
  and?: Condition[];
}

/** Anchor a tree walk by id or name (mirrors the API's value resolution). */
function treeAnchor(
  records: Record<string, unknown>[],
  value: unknown,
): Record<string, unknown> | undefined {
  if (typeof value !== "string" || value === "") return undefined;
  return (
    records.find((record) => record.id === value) ?? records.find((record) => record.name === value)
  );
}

/** Ids in the anchor's subtree (or ancestor chain) for mock filtering. */
function treeMatchIds(records: Record<string, unknown>[], condition: Condition): Set<unknown> {
  const matched = new Set<unknown>();
  const anchor = treeAnchor(records, condition.value);
  if (anchor === undefined) return matched;
  const descendants = condition.op === "descendant_of";
  if (condition.include_self === true) matched.add(anchor.id);
  if (descendants) {
    let frontier: unknown[] = [anchor.id];
    const seen = new Set<unknown>(frontier);
    while (frontier.length > 0) {
      const next: unknown[] = [];
      for (const record of records) {
        if (frontier.includes(record.parent) && !seen.has(record.id)) {
          seen.add(record.id);
          matched.add(record.id);
          next.push(record.id);
        }
      }
      frontier = next;
    }
    return matched;
  }
  let current = anchor.parent;
  const seen = new Set<unknown>([anchor.id]);
  while (current !== null && current !== undefined && !seen.has(current)) {
    seen.add(current);
    matched.add(current);
    current = records.find((record) => record.id === current)?.parent;
  }
  return matched;
}

function matchesCondition(
  records: Record<string, unknown>[],
  record: Record<string, unknown>,
  condition: Condition,
): boolean {
  if (condition.and !== undefined) {
    return condition.and.every((child) => matchesCondition(records, record, child));
  }
  if (condition.field === undefined) return true;
  if (condition.op === "descendant_of" || condition.op === "ancestor_of") {
    // The mock filters one entity's records, so the walk anchors against
    // the same in-memory list (ids are unique across the mock).
    return treeMatchIds(records, condition).has(record.id);
  }
  const actual = record[condition.field];
  switch (condition.op) {
    case "=":
      return actual === condition.value;
    case "in":
      return Array.isArray(condition.value) && condition.value.includes(actual);
    case "is_null":
      return actual === null || actual === undefined || actual === "";
    case "like": {
      if (typeof actual !== "string" || typeof condition.value !== "string") return false;
      const pattern = `^${condition.value.replace(/%/g, ".*")}$`;
      return new RegExp(pattern, "i").test(actual);
    }
    default:
      return true;
  }
}

function parseFilters(raw: string | null): Condition | null {
  if (raw === null || raw === "") return null;
  try {
    const parsed: unknown = JSON.parse(raw);
    if (typeof parsed === "object" && parsed !== null) return parsed;
    return null;
  } catch {
    return null;
  }
}

/**
 * Minimal in-memory backend for view tests: compiled metadata with ETag
 * support plus list/get/create/update for one entity. Tests override single
 * routes with `server.use(...)` for 400/409 cases.
 */
export function fakeBackend(entity: string, options: FakeBackendOptions): HttpHandler[] {
  const etag = options.etag ?? '"1:abc"';
  const records = (options.records ?? []).map((record) => ({ ...record }));
  let sequence = records.length + 1;

  return [
    http.get(`/api/v1/meta/${entity}`, ({ request }) => {
      if (request.headers.get("if-none-match") === etag) {
        return new HttpResponse(null, { status: 304 });
      }
      return HttpResponse.json(options.meta, { headers: { ETag: etag } });
    }),
    http.get(`/api/v1/meta/${entity}/views/:viewType`, ({ params, request }) => {
      const viewType = params.viewType;
      const view =
        viewType === "form"
          ? options.formView
          : viewType === "kanban"
            ? options.kanbanView
            : viewType === "calendar"
              ? options.calendarView
              : options.listView;
      if (view === undefined) {
        return HttpResponse.json({ title: "not found" }, { status: 404 });
      }
      if (request.headers.get("if-none-match") === etag) {
        return new HttpResponse(null, { status: 304 });
      }
      return HttpResponse.json(view, { headers: { ETag: etag } });
    }),
    http.get(`/api/v1/resource/${entity}`, ({ request }) => {
      const url = new URL(request.url);
      const filters = parseFilters(url.searchParams.get("filters"));
      const orderBy = url.searchParams.get("order_by");
      const limit = Number(url.searchParams.get("limit") ?? "20");
      const cursor = url.searchParams.get("cursor");
      let items = [...records];
      if (filters !== null) {
        items = items.filter((record) => matchesCondition(records, record, filters));
      }
      if (orderBy !== null && orderBy !== "") {
        const descending = orderBy.startsWith("-");
        const field = descending ? orderBy.slice(1) : orderBy;
        items.sort((a, b) => {
          const left = a[field];
          const right = b[field];
          if (left === right) return 0;
          if (left === undefined || left === null) return 1;
          if (right === undefined || right === null) return -1;
          return (left < right ? -1 : 1) * (descending ? -1 : 1);
        });
      }
      const offset = cursor === null ? 0 : Number(cursor);
      const page = items.slice(offset, offset + limit);
      const next = offset + limit < items.length ? String(offset + limit) : null;
      return HttpResponse.json({ items: page, next_cursor: next });
    }),
    http.get(`/api/v1/resource/${entity}/:id`, ({ params }) => {
      const found = records.find((record) => record.id === params.id);
      if (found === undefined) {
        return HttpResponse.json({ title: "not found" }, { status: 404 });
      }
      return HttpResponse.json(found);
    }),
    http.post(`/api/v1/resource/${entity}`, async ({ request }) => {
      const body = (await request.json()) as Record<string, unknown>;
      const created = { ...body, id: `rec-${sequence}`, version: 1 };
      sequence += 1;
      records.push(created);
      return HttpResponse.json(created, { status: 201 });
    }),
    http.patch(`/api/v1/resource/${entity}/:id`, async ({ params, request }) => {
      const index = records.findIndex((record) => record.id === params.id);
      if (index === -1) {
        return HttpResponse.json({ title: "not found" }, { status: 404 });
      }
      const body = (await request.json()) as Record<string, unknown>;
      const current = records[index] as Record<string, unknown>;
      if (body.version !== current.version) {
        return HttpResponse.json(
          { title: "modified concurrently", details: { current_version: current.version } },
          { status: 409 },
        );
      }
      const next = { ...current, ...body, version: (current.version as number) + 1 };
      records[index] = next;
      return HttpResponse.json(next);
    }),
    http.get("/api/v1/me", () => {
      return HttpResponse.json({ user_id: "user-1", tenant_id: "tenant-1" });
    }),
    ...(options.settings !== undefined
      ? [
          http.get(`/api/v1/settings/${entity}`, () => {
            return HttpResponse.json(options.settings?.record);
          }),
          http.patch(`/api/v1/settings/${entity}`, async ({ request }) => {
            const body = (await request.json()) as Record<string, unknown>;
            const current = options.settings?.record as Record<string, unknown>;
            if (options.settings?.conflictOnce === true) {
              options.settings.conflictOnce = false;
              options.settings.record = { ...current, version: 2 };
              return HttpResponse.json(
                { title: "modified concurrently", details: { current_version: 2 } },
                { status: 409 },
              );
            }
            if (body.version !== current.version) {
              return HttpResponse.json(
                {
                  title: "modified concurrently",
                  details: { current_version: current.version },
                },
                { status: 409 },
              );
            }
            const next = { ...current, ...body, version: (current.version as number) + 1 };
            if (options.settings !== undefined) options.settings.record = next;
            return HttpResponse.json(next);
          }),
        ]
      : []),
    http.get("/api/v1/meta/navigation", () => {
      return HttpResponse.json({
        navigation: options.navigation ?? [
          { section: "Entities", label: entity, path: `/app/${entity}` },
        ],
        enabled_modules: options.enabledModules,
      });
    }),
    http.post("/api/v1/session/switch-tenant", () => {
      return noContent();
    }),
    http.get("/api/v1/session/tenants", () => {
      return HttpResponse.json(
        options.tenants ?? [
          { id: "tenant-1", name: "Acme", slug: "acme", current: true },
          { id: "tenant-2", name: "Globex", slug: "globex", current: false },
        ],
      );
    }),
  ];
}
