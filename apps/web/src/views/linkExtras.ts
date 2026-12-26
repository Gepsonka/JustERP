import { useI18n, type FieldDef } from "@justerp/engine";
import type { DynamicLinkWidgetExtra, LinkOption, LinkWidgetExtra } from "@justerp/ui";
import { useQueryClient } from "@tanstack/react-query";
import { useCallback } from "react";
import { getApi } from "../app/api.js";
import { linkTarget, loadLinkTitle, targetMeta, type MetaSource } from "./linkTitles.js";

export type LinkExtras = Partial<LinkWidgetExtra> & Partial<DynamicLinkWidgetExtra>;

function targetList(def: FieldDef): string[] {
  const raw: unknown = def.options?.targets;
  if (!Array.isArray(raw)) return [];
  return raw.filter((item): item is string => typeof item === "string");
}

/** Display title for one search hit: the target title field, else `name`, else the id. */
function toLinkOption(
  item: Record<string, unknown>,
  titleField: string | null | undefined,
): LinkOption {
  // eslint-disable-next-line @typescript-eslint/no-base-to-string -- the value is a JSON scalar at runtime; String() is the intended conversion
  const id = String(item.id ?? "");
  const name = typeof item.name === "string" ? item.name : null;
  const title = titleField !== undefined && titleField !== null ? item[titleField] : undefined;
  return {
    id,
    label: typeof title === "string" && title !== "" ? title : (name ?? id),
    ...(name !== null ? { name } : {}),
  };
}

async function searchTarget(
  target: string,
  source: MetaSource,
  query: string,
  signal: AbortSignal,
): Promise<LinkOption[]> {
  const meta = await targetMeta(target, source);
  const titleField = meta.title_field ?? meta.search_fields?.[0];
  const result = await getApi().searchLinks(target, query, { signal });
  return result.items.map((item) => toLinkOption(item, titleField));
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
