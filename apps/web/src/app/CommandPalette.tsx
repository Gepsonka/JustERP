import { useState } from "react";
import type { JSX } from "react";
import { useNavigate } from "react-router-dom";
import { useIsTenantAdmin, useUiStore, type FrontendNavigationEntry } from "@justerp/engine";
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
import { useNavigation } from "../engine/navigation.js";

interface PaletteItem {
  key: string;
  label: string;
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
 * page, and every `/app/{entity}` entry additionally offers a \"New …\"
 * item — except singleton settings entries (issue 180), which open
 * their form directly and have no new-record page. Pure over the entries
 * so tests cover the mapping without routing.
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
      items.push({
        key: `${entry.path}/new`,
        label: `${entry.section} / New ${entityLabel(entity)}`,
        hint: `${entry.path}/new`,
        path: `${entry.path}/new`,
        icon: entry.icon,
      });
    }
  }
  return items;
}

/**
 * Static palette item for the Apps catalog (issue #84): a shell entry,
 * not a navigation response entry, visible to tenant admins only.
 * Exported for tests.
 */
export function catalogPaletteItems(isAdmin: boolean): PaletteItem[] {
  if (!isAdmin) return [];
  return [
    {
      key: "/apps",
      label: "Administration / Apps catalog",
      hint: "/apps",
      path: "/apps",
    },
  ];
}

function matches(item: PaletteItem, query: string): boolean {
  const needle = query.trim().toLowerCase();
  if (needle === "") return true;
  return item.label.toLowerCase().includes(needle) || item.hint.toLowerCase().includes(needle);
}

/**
 * Command palette (`ARCHITECTURE.md` §17.1): `Cmd/Ctrl+K` jumps to any
 * navigation entry or new-record page. A `Command` inside a `Dialog`, opened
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
  const [query, setQuery] = useState("");

  const items = [...paletteItems(navigation.data?.entries ?? []), ...catalogPaletteItems(isAdmin)];
  const visible = items.filter((item) => matches(item, query));

  function onOpenChange(next: boolean): void {
    if (!next) setQuery("");
    setOpen(next);
  }

  function choose(path: string): void {
    onOpenChange(false);
    navigate(path);
  }

  return (
    <CommandDialog open={open} onOpenChange={onOpenChange}>
      <DialogTitle className="sr-only">Command palette</DialogTitle>
      <CommandInput
        value={query}
        onValueChange={setQuery}
        placeholder="Type a page or action…"
        aria-label="Search pages and actions"
      />
      <CommandList aria-label="Pages and actions">
        {visible.length === 0 && query.trim() !== "" ? (
          <CommandEmpty>
            <p role="status" className="px-4 py-3 text-sm text-muted-foreground">
              No pages or actions match.
            </p>
          </CommandEmpty>
        ) : (
          <CommandGroup>
            {visible.map((item) => (
              <CommandItem
                key={item.key}
                value={`${item.label} ${item.hint}`}
                keywords={[item.label, item.hint]}
                onSelect={() => choose(item.path)}
              >
                {item.icon ? <Icon name={item.icon} className="size-4 shrink-0" /> : null}
                <span>{item.label}</span>{" "}
                <span className="text-xs text-muted-foreground">{item.hint}</span>
              </CommandItem>
            ))}
          </CommandGroup>
        )}
      </CommandList>
    </CommandDialog>
  );
}
