import {
  type JSX,
  type ReactNode,
  createContext,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { type LinkOwner, type LinkPlace, type PendingLink, PendingLinks } from "./pending-links.js";

const LinksContext = createContext<PendingLinks | null>(null);
const RowContext = createContext<LinkPlace["row"]>(undefined);

/**
 * Where typed links wait for their record. A form passes its own `links`, to
 * ask before it saves; a link or table outside a form gets one of its own, shared
 * by its parts.
 */
export function PendingLinksScope({
  links,
  children,
}: {
  links?: PendingLinks;
  children: ReactNode;
}): JSX.Element {
  const outer = useContext(LinksContext);
  const [own] = useState(() => new PendingLinks());
  const scope = links ?? outer ?? own;
  // Leaving gives up what was typed, and whatever waits for it.
  const owned = links ?? own;
  useEffect(() => () => owned.cancelAll(), [owned]);
  return <LinksContext.Provider value={scope}>{children}</LinksContext.Provider>;
}

/** The links inside belong to this row of a table field. */
export function LinkRow({
  table,
  rowKey,
  children,
}: {
  table: string;
  rowKey: string;
  children: ReactNode;
}): JSX.Element {
  const row = useMemo(() => ({ table, key: rowKey }), [table, rowKey]);
  return <RowContext.Provider value={row}>{children}</RowContext.Provider>;
}

export function usePendingLinks(): PendingLinks {
  const links = useContext(LinksContext);
  if (links === null) throw new Error("A link control needs a PendingLinksScope around it.");
  return links;
}

/**
 * Makes the caller the owner of the typed links of `field` while it is
 * mounted ({@link PendingLinks}); `null` when somebody else is, as in a table.
 */
export function useLinkOwner(field: string | null, owner: LinkOwner): void {
  const links = usePendingLinks();
  const latest = useRef(owner);
  useEffect(() => {
    latest.current = owner;
  });
  useEffect(() => {
    if (field === null) return;
    return links.own(field, {
      read: (place) => latest.current.read(place),
      write: (place, id) => latest.current.write(place, id),
    });
  }, [links, field]);
  // Every render may have brought other values: discarded, reloaded, edited elsewhere.
  useEffect(() => {
    if (field !== null) links.dropOutdated(field);
  });
}

/** The place of a link field here, and the text that waits in it. */
export function usePendingLink(field: string): { place: LinkPlace; link: PendingLink | null } {
  const links = usePendingLinks();
  const row = useContext(RowContext);
  const place = useMemo(() => (row === undefined ? { field } : { field, row }), [field, row]);
  const link = useSyncExternalStore(links.subscribe, () => links.get(place));
  return { place, link };
}
