import {
  useIsTenantAdmin,
  useI18n,
  useUiStore,
  type FrontendNavigationEntry,
} from "@justerp/engine";
import {
  CommandDialog,
  CommandEmpty,
  CommandGroup,
  CommandInput,
  CommandItem,
  CommandList,
  DialogTitle,
  Icon,
} from "@justerp/ui";
import { useState, type JSX } from "react";
import { useNavigate } from "react-router-dom";
import { useNavigation } from "../engine/navigation.js";

interface PaletteItem {
  key: string;
  /**
   * Display text. Server-driven entries render it verbatim; keyed entries
   * (shell-known pages) render `t(labelKey, labelArgs)` instead, with
   * `label` as the English source for tests without a provider.
   */
  label: string;
  /** Catalog key for shell-known labels (issue 254). */
  labelKey?: string;
  labelArgs?: Record<string, string>;
  hint: string;
  path: string;
  icon?: string;
}

function entityFromAppPath(path: string): string | null {
  const match = /^\/app\/([^/]+)$/.exec(path);
  return match?.[1] ?? null;
}

function entityLabel(entity: string): string {
  const [, name] = entity.split(".");
  return name ?? entity;
}

/**
 * Flatten navigation entries into palette items: every entry links to its
 * page, and every `/app/{entity}` entry additionally offers a "New …"
 * item — except singleton settings entries (issue 180), which open
 * their form directly and have no new-record page. Pure over the entries
 * so tests cover the mapping without routing. Shell-known labels carry a
 * catalog key; server labels render verbatim.
 */
export function paletteItems(entries: readonly FrontendNavigationEntry[]): PaletteItem[] {
  const items: PaletteItem[] = [];
  for (const entry of entries) {
    items.push({
      key: entry.path,
      label: `${entry.section} / ${entry.label}`,
      hint: entry.path,
      path: entry.path,
      icon: entry.icon,
    });
    // Singletons never offer New: settings-path entries would not match
    // the regex below anyway, but a flagged `/app/{entity}` entry
    // (registry fallback) must be excluded explicitly.
    if (entry.singleton === true) continue;
    const entity = entityFromAppPath(entry.path);
    if (entity !== null) {
      const name = entityLabel(entity);
      items.push({
        key: `${entry.path}/new`,
        label: `${entry.section} / New ${name}`,
        labelKey: "shell.palette.new_entry",
        labelArgs: { section: entry.section, name },
        hint: `${entry.path}/new`,
        path: `${entry.path}/new`,
        icon: entry.icon,
      });
    }
  }
  return items;
}

/** The person's own pages: in no navigation response, and nobody lacks them. */
const OWN_PAGES: readonly PaletteItem[] = [
  { key: "/app/profile", label: "Profile", labelKey: "shell.nav.profile" },
  { key: "/app/files", label: "My files", labelKey: "shell.nav.files" },
].map((page) => ({ ...page, hint: page.key, path: page.key }));

/** Shell-known admin page for the palette (label resolved via catalog). */
export interface AdminPaletteEntry {
  key: string;
  /** Page name key (`shell.palette.admin_*`); display prefixes Administration. */
  pageKey: string;
  hint: string;
  path: string;
  icon?: string;
}

/**
 * Static palette entries for the admin area (issues #84, #92): shell
 * entries, not navigation response entries, visible to tenant admins
 * only. Labels resolve through the kernel catalog; exported for tests.
 */
export function adminPaletteItems(isAdmin: boolean): AdminPaletteEntry[] {
  if (!isAdmin) return [];
  return [
    { key: "/apps", pageKey: "shell.palette.admin_apps_catalog", hint: "/apps", path: "/apps" },
    {
      key: "/app/admin/access/matrix",
      pageKey: "shell.palette.admin_matrix",
      hint: "/app/admin/access/matrix",
      path: "/app/admin/access/matrix",
    },
    {
      key: "/app/admin/access/roles",
      pageKey: "shell.palette.admin_roles",
      hint: "/app/admin/access/roles",
      path: "/app/admin/access/roles",
    },
    {
      key: "/app/admin/access/role-profiles",
      pageKey: "shell.palette.admin_role_profiles",
      hint: "/app/admin/access/role-profiles",
      path: "/app/admin/access/role-profiles",
    },
    {
      key: "/app/admin/access/module-profiles",
      pageKey: "shell.palette.admin_module_profiles",
      hint: "/app/admin/access/module-profiles",
      path: "/app/admin/access/module-profiles",
    },
    {
      key: "/app/admin/access/user-permissions",
      pageKey: "shell.palette.admin_user_permissions",
      hint: "/app/admin/access/user-permissions",
      path: "/app/admin/access/user-permissions",
    },
    {
      key: "/app/admin/access/service-accounts",
      pageKey: "shell.palette.admin_service_accounts",
      hint: "/app/admin/access/service-accounts",
      path: "/app/admin/access/service-accounts",
    },
    {
      key: "/app/admin/access/inspector",
      pageKey: "shell.palette.admin_inspector",
      hint: "/app/admin/access/inspector",
      path: "/app/admin/access/inspector",
    },
    {
      key: "/app/admin/theme",
      pageKey: "shell.palette.admin_theme",
      hint: "/app/admin/theme",
      path: "/app/admin/theme",
    },
  ];
}

/** Backwards-compatible alias (issue #84 named it for the catalog). */
export function catalogPaletteItems(isAdmin: boolean): AdminPaletteEntry[] {
  return adminPaletteItems(isAdmin).filter((item) => item.key === "/apps");
}

/** Display text for one item: catalog translation when keyed, else verbatim. */
export function paletteLabel(
  item: PaletteItem | AdminPaletteEntry,
  t: (key: string, args?: Record<string, unknown>) => string,
): string {
  if ("pageKey" in item) {
    return `${t("shell.palette.admin")} / ${t(item.pageKey)}`;
  }
  if (item.labelKey !== undefined) {
    return t(item.labelKey, item.labelArgs);
  }
  return item.label;
}

function matches(display: string, hint: string, query: string): boolean {
  const needle = query.trim().toLowerCase();
  if (needle === "") return true;
  return display.toLowerCase().includes(needle) || hint.toLowerCase().includes(needle);
}

/**
 * Command palette (`ARCHITECTURE.md` §17.1): `Cmd/Ctrl+K` jumps to any
 * navigation entry or new-record page, and every `/app/{entity}` entry
 * additionally offers a "New …" item. A `Command` inside a `Dialog`, opened
 * from the shell's shared UI store; cmdk filters, highlights and selects
 * while Radix traps and restores focus. `Esc` closes, arrows move, `Enter`
 * or click navigates.
 */
export function CommandPalette(): JSX.Element {
  const open = useUiStore((state) => state.commandPaletteOpen);
  const setOpen = useUiStore((state) => state.setCommandPaletteOpen);
  const navigation = useNavigation();
  const navigate = useNavigate();
  const isAdmin = useIsTenantAdmin();
  const { t } = useI18n();
  const [query, setQuery] = useState("");

  const items = [
    ...paletteItems(navigation.data?.entries ?? []),
    ...OWN_PAGES,
    ...adminPaletteItems(isAdmin),
  ];
  const visible = items
    .map((item) => ({ item, display: paletteLabel(item, t) }))
    .filter(({ item, display }) => matches(display, item.hint, query));

  function onOpenChange(next: boolean): void {
    if (!next) setQuery("");
    setOpen(next);
  }

  function choose(path: string): void {
    onOpenChange(false);
    void navigate(path);
  }

  return (
    <CommandDialog open={open} onOpenChange={onOpenChange}>
      <DialogTitle className="sr-only">{t("shell.nav.command_title")}</DialogTitle>
      <CommandInput
        value={query}
        onValueChange={setQuery}
        placeholder={t("shell.nav.search_placeholder")}
        aria-label={t("shell.nav.command_search_label")}
      />
      <CommandList aria-label={t("shell.nav.command_search_label")}>
        {visible.length === 0 && query.trim() !== "" ? (
          <CommandEmpty>
            <p role="status" className="px-4 py-3 text-sm text-muted-foreground">
              {t("shell.nav.command_empty")}
            </p>
          </CommandEmpty>
        ) : (
          <CommandGroup>
            {visible.map(({ item, display }) => (
              <CommandItem
                key={item.key}
                value={`${display} ${item.hint}`}
                keywords={[display, item.hint]}
                onSelect={() => choose(item.path)}
              >
                {item.icon ? <Icon name={item.icon} className="size-4 shrink-0" /> : null}
                <span>{display}</span>{" "}
                <span className="text-xs text-muted-foreground">{item.hint}</span>
              </CommandItem>
            ))}
          </CommandGroup>
        )}
      </CommandList>
    </CommandDialog>
  );
}
