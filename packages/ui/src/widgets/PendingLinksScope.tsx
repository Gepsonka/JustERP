import {
  type JSX,
  type ReactNode,
  createContext,
  useContext,
  useEffect,
  useMemo,
  useState,
  useSyncExternalStore,
} from "react";
import { type LinkPlace, type PendingLink, PendingLinks } from "./pending-links.js";

const LinksContext = createContext<PendingLinks | null>(null);
const RowContext = createContext<LinkPlace["row"]>(undefined);

/**
 * Where typed links wait for their record. A form passes its own `links`, to
 * ask before it saves; a link or table on its own page gets one of its own.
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
  // Whoever is gone has nothing to write to any more.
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

/** The place of a link field here, and the text that waits in it. */
export function usePendingLink(field: string): { place: LinkPlace; link: PendingLink | null } {
  const links = usePendingLinks();
  const row = useContext(RowContext);
  const place = useMemo(() => (row === undefined ? { field } : { field, row }), [field, row]);
  const link = useSyncExternalStore(links.subscribe, () => links.get(place));
  return { place, link };
}
