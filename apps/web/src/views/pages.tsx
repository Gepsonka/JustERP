import {
  entityFromSettingsPath,
  settingsPathFor,
  type FrontendNavigationEntry,
} from "@justerp/engine";
import type { JSX } from "react";
import { Navigate, useParams } from "react-router-dom";
import { UnknownPage } from "../app/UnknownPage.js";
import { useEntityMeta } from "../engine/metadata.js";
import { useNavigation } from "../engine/navigation.js";
import { EntityViews } from "./EntityViews.js";
import { FormView } from "./FormView.js";

/**
 * Singleton evidence for one entity (issue 180): a settings entry in the
 * menu, a registry entry flagged `singleton`, or compiled metadata with
 * `singleton: true`. Navigation is permission-filtered, so a settings row
 * is only evidence when the caller may read the entity.
 */
function singletonTarget(
  entity: string,
  entries: readonly FrontendNavigationEntry[],
  metaSingleton: boolean | undefined,
): string | null {
  const settingsEntry = entries.find((entry) => entityFromSettingsPath(entry.path) === entity);
  if (settingsEntry !== undefined) return settingsEntry.path;
  const flagged = entries.some(
    (entry) => entry.path === `/app/${entity}` && entry.singleton === true,
  );
  if (flagged || metaSingleton === true) return settingsPathFor(entity);
  return null;
}

/**
 * Gate for the record routes: a singleton entity never shows a list or a
 * record form — `/app/{entity}` and `/app/{entity}/new` bounce to its
 * settings form (replace, so Back skips the list that never rendered).
 * While the menu loads there is nothing to decide on, so a status
 * message holds the fort; metadata evidence redirects as soon as it
 * arrives without waiting for the menu.
 */
function SingletonGate({
  entity,
  children,
}: {
  entity: string;
  children: JSX.Element;
}): JSX.Element {
  const navigation = useNavigation();
  const metaQuery = useEntityMeta(entity);
  const target = singletonTarget(
    entity,
    navigation.data?.entries ?? [],
    metaQuery.data?.data.singleton,
  );
  if (target !== null) return <Navigate to={target} replace />;
  if (navigation.isPending) return <p role="status">Loading…</p>;
  return children;
}

/**
 * Entity keys are `module.Name`. A path without the dot is no list and no record: it is the
 * page of a module that is not loaded (yet), or of none.
 */
function isEntityKey(entity: string): boolean {
  return entity.includes(".");
}

export function ListPage(): JSX.Element {
  const { entity } = useParams();
  if (entity === undefined || entity === "") {
    return <p role="alert">Missing entity in the URL.</p>;
  }
  if (!isEntityKey(entity)) return <UnknownPage />;
  return (
    <SingletonGate entity={entity}>
      <EntityViews key={entity} entity={entity} />
    </SingletonGate>
  );
}

export function FormPage(): JSX.Element {
  const { entity, id } = useParams();
  if (entity === undefined || entity === "") {
    return <p role="alert">Missing entity in the URL.</p>;
  }
  if (!isEntityKey(entity)) return <UnknownPage />;
  if (id === undefined || id === "" || id === "new") {
    return (
      <SingletonGate entity={entity}>
        <FormView entity={entity} documentId={null} />
      </SingletonGate>
    );
  }
  return (
    <SingletonGate entity={entity}>
      <FormView entity={entity} documentId={id} />
    </SingletonGate>
  );
}

/**
 * Singleton settings page (issue 180): the entity's form rendered
 * directly at `/app/settings/{entity}` — no list, no New, no delete.
 * The heading is the entity label; the document loads lazily through
 * `GET /api/v1/settings/{entity}` and saves through `PATCH` with the
 * version (conflict banner as in the normal form).
 */
export function SettingsPage(): JSX.Element {
  const { entity } = useParams();
  if (entity === undefined || entity === "") {
    return <p role="alert">Missing entity in the URL.</p>;
  }
  return <FormView key={entity} entity={entity} documentId={null} settings />;
}
