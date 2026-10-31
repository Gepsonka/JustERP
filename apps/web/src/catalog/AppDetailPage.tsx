import { useState } from "react";
import type { JSX } from "react";
import { Link, useParams } from "react-router-dom";
import { LayoutGrid } from "lucide-react";
import {
  ApiError,
  canDisable,
  canEnable,
  moduleStateLabel,
  useIsTenantAdmin,
} from "@justerp/engine";
import {
  Badge,
  Button,
  Card,
  CardContent,
  CardHeader,
  CardTitle,
  Icon,
  Skeleton,
} from "@justerp/ui";
import { ModuleActionDialog, type ModuleActionMode } from "./ModuleActionDialog.js";
import { useModuleDetail } from "./useModules.js";

/**
 * App detail page (issue #84): description, version, dependencies and
 * state for one module, with Enable and Disable behind their
 * dependency-impact previews. Installing and upgrading stay with the
 * platform operator (no API yet): modules that are not installed show
 * the operator note instead of an Enable button. Only tenant admins
 * may change state; everyone else sees an explanatory note and the
 * backend still enforces the role on a direct call (403).
 */
export function AppDetailPage(): JSX.Element {
  const { name = "" } = useParams();
  const detail = useModuleDetail(name);
  const isAdmin = useIsTenantAdmin();
  const [action, setAction] = useState<ModuleActionMode | null>(null);

  if (detail.isPending) {
    return (
      <div className="space-y-4" role="status" aria-label="Loading app details">
        <Skeleton className="h-8 w-48" />
        <Skeleton className="h-24 w-full" />
        <Skeleton className="h-16 w-full" />
      </div>
    );
  }

  if (detail.isError) {
    const notFound = detail.error instanceof ApiError && detail.error.isNotFound();
    const forbidden = detail.error instanceof ApiError && detail.error.isForbidden();
    return (
      <div className="space-y-2">
        <h1 className="text-2xl font-semibold tracking-tight">App details</h1>
        <div role="alert" className="flex flex-col gap-2 text-sm">
          <p>
            {notFound
              ? `No app named "${name}" was found.`
              : forbidden
                ? "You do not have access to the app catalog."
                : "Could not load the app details."}
          </p>
          {notFound !== true && forbidden !== true && (
            <p className="text-muted-foreground">
              {detail.error instanceof Error ? detail.error.message : "Unknown error."}
            </p>
          )}
          <div className="flex flex-wrap gap-2">
            <Link
              to="/apps"
              className="inline-flex min-h-[44px] items-center justify-center rounded-md border border-input bg-background px-4 font-medium focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background"
            >
              Back to Apps
            </Link>
            <button
              type="button"
              onClick={() => void detail.refetch()}
              className="inline-flex min-h-[44px] items-center justify-center rounded-md border border-input bg-background px-4 font-medium focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background"
            >
              Retry
            </button>
          </div>
        </div>
      </div>
    );
  }

  const module = detail.data;
  const showOperatorNote = !module.installed;
  const showEnable = canEnable(module) && isAdmin;
  const showDisable = canDisable(module) && isAdmin;
  const showAdminNote = (canEnable(module) || canDisable(module)) && !isAdmin;

  return (
    <div className="space-y-6">
      <div>
        <Link
          to="/apps"
          className="text-sm text-muted-foreground underline-offset-4 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background"
        >
          ← Back to Apps
        </Link>
        <div className="mt-2 flex flex-wrap items-center gap-3">
          {module.icon !== null ? (
            <Icon name={module.icon} className="size-8 shrink-0" aria-hidden="true" />
          ) : (
            <LayoutGrid aria-hidden="true" className="size-8 shrink-0" />
          )}
          <h1 className="text-2xl font-semibold tracking-tight">{module.title}</h1>
          <Badge variant={module.enabled ? "default" : module.installed ? "secondary" : "outline"}>
            {moduleStateLabel(module)}
          </Badge>
        </div>
        {module.summary !== null && (
          <p className="mt-1 text-sm text-muted-foreground">{module.summary}</p>
        )}
      </div>

      <Card>
        <CardHeader>
          <CardTitle>About</CardTitle>
        </CardHeader>
        <CardContent>
          <dl className="grid grid-cols-1 gap-3 text-sm sm:grid-cols-2">
            <div>
              <dt className="font-medium">Version</dt>
              <dd className="text-muted-foreground">{module.version}</dd>
            </div>
            <div>
              <dt className="font-medium">Category</dt>
              <dd className="text-muted-foreground">{module.category ?? "Uncategorized"}</dd>
            </div>
            {module.author !== null && (
              <div>
                <dt className="font-medium">Author</dt>
                <dd className="text-muted-foreground">{module.author}</dd>
              </div>
            )}
            {module.website !== null && (
              <div>
                <dt className="font-medium">Website</dt>
                <dd>
                  <a
                    href={module.website}
                    target="_blank"
                    rel="noreferrer"
                    className="text-primary underline-offset-4 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background"
                  >
                    {module.website}
                  </a>
                </dd>
              </div>
            )}
            <div>
              <dt className="font-medium">Type</dt>
              <dd className="text-muted-foreground">
                {module.application ? "App" : "Technical module"}
              </dd>
            </div>
          </dl>
          {module.description !== null && module.description.length > 0 && (
            <p className="mt-4 text-sm">{module.description}</p>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Dependencies</CardTitle>
        </CardHeader>
        <CardContent>
          {module.depends.length === 0 ? (
            <p className="text-sm text-muted-foreground">No dependencies.</p>
          ) : (
            <ul className="list-disc space-y-1 pl-5 text-sm">
              {module.depends.map((dependency) => (
                <li key={dependency}>
                  <code>{dependency}</code>
                </li>
              ))}
            </ul>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Provides</CardTitle>
        </CardHeader>
        <CardContent>
          {module.provides_entities.length === 0 &&
          module.provides_roles.length === 0 &&
          module.provides_features.length === 0 ? (
            <p className="text-sm text-muted-foreground">
              This module does not provide entities, roles or features.
            </p>
          ) : (
            <div className="space-y-4">
              {module.provides_entities.length > 0 && (
                <div>
                  <h3 className="text-sm font-medium">Entities</h3>
                  <ul className="mt-1 list-disc space-y-1 pl-5 text-sm">
                    {module.provides_entities.map((entity) => (
                      <li key={entity.key}>{entity.label}</li>
                    ))}
                  </ul>
                </div>
              )}
              {module.provides_roles.length > 0 && (
                <div>
                  <h3 className="text-sm font-medium">Roles</h3>
                  <ul className="mt-1 list-disc space-y-1 pl-5 text-sm">
                    {module.provides_roles.map((role) => (
                      <li key={role}>{role}</li>
                    ))}
                  </ul>
                </div>
              )}
              {module.provides_features.length > 0 && (
                <div>
                  <h3 className="text-sm font-medium">Features</h3>
                  <ul className="mt-1 list-disc space-y-1 pl-5 text-sm">
                    {module.provides_features.map((feature) => (
                      <li key={feature}>
                        <code>{feature}</code>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Works without</CardTitle>
        </CardHeader>
        <CardContent>
          {module.unmet_uses.length === 0 ? (
            <p className="text-sm text-muted-foreground">
              Every optional feature this app uses is available.
            </p>
          ) : (
            <div className="space-y-2">
              <p className="text-sm text-muted-foreground">
                This app keeps working without these features; only the affected
                functionality is off.
              </p>
              <ul className="list-disc space-y-1 pl-5 text-sm">
                {module.unmet_uses.map((use) => (
                  <li key={use.feature}>
                    <code>{use.feature}</code> is off
                    {use.providers.length > 0 ? (
                      <span>
                        {" "}— add {use.providers.join(", ")} for full functionality
                      </span>
                    ) : (
                      <span> — no app in this installation provides it</span>
                    )}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Manage</CardTitle>
        </CardHeader>
        <CardContent>
          {showOperatorNote ? (
            <p role="note" className="text-sm text-muted-foreground">
              This module is not installed yet. Installing and upgrading modules is done by your
              platform operator.
            </p>
          ) : (
            <div className="flex flex-wrap gap-2">
              {showEnable && (
                <Button type="button" onClick={() => setAction("enable")} className="min-h-[44px]">
                  Enable
                </Button>
              )}
              {showDisable && (
                <Button
                  type="button"
                  variant="destructive"
                  onClick={() => setAction("disable")}
                  className="min-h-[44px]"
                >
                  Disable
                </Button>
              )}
              {showAdminNote && (
                <p role="note" className="text-sm text-muted-foreground">
                  Only tenant admins can enable or disable apps.
                </p>
              )}
            </div>
          )}
        </CardContent>
      </Card>

      {action !== null && (
        <ModuleActionDialog
          open={action !== null}
          onOpenChange={(open) => {
            if (!open) setAction(null);
          }}
          mode={action}
          moduleName={module.name}
          moduleTitle={module.title}
        />
      )}
    </div>
  );
}
