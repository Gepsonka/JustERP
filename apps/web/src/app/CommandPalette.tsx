import { useEffect, useMemo, useState } from "react";
import type { JSX } from "react";
import { useNavigate } from "react-router-dom";
import { useUiStore, type FrontendNavigationEntry } from "@justerp/engine";
import { useNavigation } from "../engine/navigation.js";

interface PaletteItem {
  key: string;
  label: string;
  hint: string;
  path: string;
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
 * item. Pure over the entries so tests cover the mapping without routing.
 */
export function paletteItems(entries: readonly FrontendNavigationEntry[]): PaletteItem[] {
  const items: PaletteItem[] = [];
  for (const entry of entries) {
    items.push({
      key: entry.path,
      label: `${entry.section} / ${entry.label}`,
      hint: entry.path,
      path: entry.path,
    });
    const entity = entityFromAppPath(entry.path);
    if (entity !== null) {
      items.push({
        key: `${entry.path}/new`,
        label: `${entry.section} / New ${entityLabel(entity)}`,
        hint: `${entry.path}/new`,
        path: `${entry.path}/new`,
      });
    }
  }
  return items;
}

function matches(item: PaletteItem, query: string): boolean {
  const needle = query.trim().toLowerCase();
  if (needle === "") return true;
  return item.label.toLowerCase().includes(needle) || item.hint.toLowerCase().includes(needle);
}

/**
 * Command palette (`ARCHITECTURE.md` §17.1): `Cmd/Ctrl+K` jumps to any
 * navigation entry or new-record page. Opens from the shell's shared UI
 * store; `Esc` closes, arrows move, `Enter` navigates.
 */
export function CommandPalette(): JSX.Element | null {
  const open = useUiStore((state) => state.commandPaletteOpen);
  const setOpen = useUiStore((state) => state.setCommandPaletteOpen);
  const navigation = useNavigation();
  const navigate = useNavigate();
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);

  const items = useMemo<PaletteItem[]>(
    () => paletteItems(navigation.data?.entries ?? []),
    [navigation.data],
  );
  const visible = useMemo<PaletteItem[]>(
    () => items.filter((item) => matches(item, query)),
    [items, query],
  );

  useEffect(() => {
    if (!open) return;
    setQuery("");
    setActive(0);
  }, [open]);

  useEffect(() => {
    if (!open) return;
    if (active >= visible.length) setActive(0);
  }, [open, active, visible.length]);

  if (!open) return null;

  function choose(path: string): void {
    setOpen(false);
    navigate(path);
  }

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Command palette"
      className="fixed inset-0 z-50 flex items-start justify-center bg-black/50 p-4 pt-24"
      onClick={() => setOpen(false)}
    >
      <div
        className="w-full max-w-md overflow-hidden rounded-lg border border-border bg-card shadow-lg"
        onClick={(event) => event.stopPropagation()}
      >
        <input
          // eslint-disable-next-line jsx-a11y/no-autofocus
          autoFocus
          type="search"
          role="combobox"
          aria-expanded="true"
          aria-controls="palette-options"
          aria-activedescendant={visible.length > 0 ? `palette-${active}` : undefined}
          aria-label="Search pages and actions"
          placeholder="Type a page or action…"
          value={query}
          onChange={(event) => {
            setQuery(event.target.value);
            setActive(0);
          }}
          onKeyDown={(event) => {
            if (event.key === "ArrowDown") {
              event.preventDefault();
              setActive((index) => (visible.length === 0 ? 0 : (index + 1) % visible.length));
            } else if (event.key === "ArrowUp") {
              event.preventDefault();
              setActive((index) =>
                visible.length === 0 ? 0 : (index - 1 + visible.length) % visible.length,
              );
            } else if (event.key === "Enter") {
              event.preventDefault();
              const item = visible[active];
              if (item !== undefined) choose(item.path);
            } else if (event.key === "Escape") {
              event.preventDefault();
              setOpen(false);
            }
          }}
          className="w-full border-b border-border bg-transparent px-4 py-3 text-sm outline-none"
        />
        {visible.length === 0 ? (
          <p role="status" className="px-4 py-3 text-sm text-muted-foreground">
            No pages or actions match.
          </p>
        ) : (
          <ul id="palette-options" role="listbox" className="max-h-64 overflow-auto p-1">
            {visible.map((item, index) => (
              <li
                key={item.key}
                id={`palette-${index}`}
                role="option"
                aria-selected={index === active}
                onMouseEnter={() => setActive(index)}
                onClick={() => choose(item.path)}
                className={`cursor-pointer rounded-md px-3 py-2 text-sm ${
                  index === active ? "bg-accent text-accent-foreground" : ""
                }`}
              >
                <span>{item.label}</span>{" "}
                <span className="text-xs text-muted-foreground">{item.hint}</span>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}
