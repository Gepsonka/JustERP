import { useI18n, type EntityMeta, type FieldDef } from "@justerp/engine";
import type { DynamicLinkWidgetExtra, LinkOption, LinkWidgetExtra } from "@justerp/ui";
import { useQueryClient } from "@tanstack/react-query";
import { useCallback } from "react";
import { getApi } from "../app/api.js";
import { linkTarget, linkTitle, loadLinkTitle, targetMeta, type MetaSource } from "./linkTitles.js";

export type LinkExtras = Partial<LinkWidgetExtra> & Partial<DynamicLinkWidgetExtra>;

function targetList(def: FieldDef): string[] {
  const raw: unknown = def.options?.targets;
  if (!Array.isArray(raw)) return [];
  return raw.filter((item): item is string => typeof item === "string");
}

/** One search hit, under the name it will have once it is picked. */
function toLinkOption(meta: EntityMeta, item: Record<string, unknown>): LinkOption {
  const { id, name } = item;
  const codes = (meta.search_fields ?? [])
    .map((field) => item[field])
    .filter((value): value is string => typeof value === "string" && value !== "");
  return {
    id: typeof id === "string" ? id : "",
    label: linkTitle(meta, item),
    ...(typeof name === "string" ? { name } : {}),
    codes,
  };
}

/** What a search finds, called as it is everywhere else and as far as the user may read it. */
export async function searchTarget(
  target: string,
  source: MetaSource,
  query: string,
  signal: AbortSignal,
): Promise<LinkOption[]> {
  const meta = await targetMeta(target, source);
  const result = await getApi().searchLinks(target, query, { signal });
  return result.items.map((item) => toLinkOption(meta, item));
}

/**
 * Search and title callbacks for the link widgets of a field; other types get
 * none. The function stays the same, so rows that were given it are not
 * rendered again.
 */
export function useLinkExtras(): (def: FieldDef) => LinkExtras {
  const queryClient = useQueryClient();
  const { language } = useI18n();
  return useCallback(
    (def: FieldDef): LinkExtras => {
      const source = { queryClient, language };
      if (def.type === "link") {
        const target = linkTarget(def);
        if (target === null) return {};
        return {
          onSearch: (query, signal) => searchTarget(target, source, query, signal),
          loadLabel: (id) => loadLinkTitle(target, id, source),
        };
      }
      if (def.type === "dynamic_link") {
        const targets = targetList(def);
        if (targets.length === 0) return {};
        return {
          targets: targets.map((key) => ({ key, label: key })),
          onSearchTarget: (target, query, signal) => searchTarget(target, source, query, signal),
          loadLabelTarget: (target, id) => loadLinkTitle(target, id, source),
        };
      }
      return {};
    },
    [queryClient, language],
  );
}
