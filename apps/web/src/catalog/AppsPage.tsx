import { useState } from "react";
import type { JSX } from "react";
import { Link } from "react-router-dom";
import { LayoutGrid } from "lucide-react";
import { filterModules, moduleCategories, moduleStateLabel } from "@justerp/engine";
import {
  Badge,
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
  Icon,
  Input,
  Label,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  Skeleton,
  Switch,
} from "@justerp/ui";
import { useModuleCatalog } from "./useModules.js";

/**
 * Apps catalog grid (issue #84): search, category filter and the
 * apps-vs-all-modules toggle over `GET /api/v1/modules`. Every member
 * may browse; enabling and disabling happen on the detail page and need
 * the Tenant Admin role. Tenant admins reach this page from the sidebar
 * "Apps catalog" entry and the command palette.
 */
export function AppsPage(): JSX.Element {
  const catalog = useModuleCatalog();
  const [query, setQuery] = useState("");
  const [category, setCategory] = useState<string | null>(null);
  const [appsOnly, setAppsOnly] = useState(true);

  const modules = catalog.data ?? [];
  const visible = filterModules(modules, { query, category, appsOnly });

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">Apps</h1>
        <p className="mt-1 text-sm text-muted-foreground">
          Browse the apps available to this workspace and manage which ones are enabled.
        </p>
      </div>

      <div className="flex flex-col gap-4 sm:flex-row sm:flex-wrap sm:items-end">
        <div className="flex w-full max-w-sm flex-col gap-1.5">
          <Label htmlFor="apps-search">Search apps</Label>
          <Input
            id="apps-search"
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Name or keyword…"
            autoComplete="off"
          />
        </div>
        <div className="flex w-full max-w-60 flex-col gap-1.5">
          <Label htmlFor="apps-category">Category</Label>
          <Select
            value={category ?? "__all"}
            onValueChange={(value) => setCategory(value === "__all" ? null : value)}
          >
            <SelectTrigger id="apps-category">
              <SelectValue placeholder="All categories" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="__all">All categories</SelectItem>
              {moduleCategories(modules).map((name) => (
                <SelectItem key={name} value={name}>
                  {name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <div className="flex min-h-[44px] items-center gap-2">
          <Switch
            id="apps-only"
            checked={appsOnly}
            onCheckedChange={setAppsOnly}
            aria-describedby="apps-only-hint"
          />
          <div>
            <Label htmlFor="apps-only">Apps only</Label>
            <p id="apps-only-hint" className="text-xs text-muted-foreground">
              Hide technical modules.
            </p>
          </div>
        </div>
      </div>

      {catalog.isPending ? (
        <div
          role="status"
          aria-label="Loading apps"
          className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3"
        >
          {[0, 1, 2, 3, 4, 5].map((index) => (
            <Skeleton key={index} className="h-36 w-full" />
          ))}
        </div>
      ) : catalog.isError ? (
        <div role="alert" className="flex flex-col gap-2 text-sm">
          <p>Could not load the app catalog.</p>
          <p className="text-muted-foreground">
            {catalog.error instanceof Error ? catalog.error.message : "Unknown error."}
          </p>
          <button
            type="button"
            onClick={() => void catalog.refetch()}
            className="inline-flex min-h-[44px] items-center justify-center self-start rounded-md border border-input bg-background px-4 font-medium focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background"
          >
            Retry
          </button>
        </div>
      ) : visible.length === 0 ? (
        <p role="status" className="text-sm text-muted-foreground">
          {modules.length === 0
            ? "No apps are available in this workspace yet."
            : "No apps match the current search."}
        </p>
      ) : (
        <>
          <p role="status" className="text-sm text-muted-foreground">
            {visible.length === 1 ? "1 app" : `${visible.length} apps`}
            {appsOnly ? " (apps only)" : ""}.
          </p>
          <ul className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
            {visible.map((module) => (
              <li key={module.name}>
                <Link
                  to={`/apps/${module.name}`}
                  aria-label={`${module.title} — ${moduleStateLabel(module)}`}
                  className="block h-full rounded-lg focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background"
                >
                  <Card className="flex h-full flex-col transition-colors hover:bg-muted">
                    <CardHeader className="flex-row items-center gap-3 space-y-0">
                      {module.icon !== null ? (
                        <Icon name={module.icon} className="size-6 shrink-0" aria-hidden="true" />
                      ) : (
                        <LayoutGrid aria-hidden="true" className="size-6 shrink-0" />
                      )}
                      <div className="min-w-0">
                        <CardTitle className="truncate">{module.title}</CardTitle>
                        <CardDescription className="truncate">
                          {module.category ?? "Uncategorized"}
                        </CardDescription>
                      </div>
                      <Badge
                        className="ml-auto shrink-0"
                        variant={
                          module.enabled ? "default" : module.installed ? "secondary" : "outline"
                        }
                      >
                        {moduleStateLabel(module)}
                      </Badge>
                    </CardHeader>
                    <CardContent>
                      <p className="line-clamp-2 text-sm text-muted-foreground">
                        {module.summary ?? "No description."}
                      </p>
                    </CardContent>
                  </Card>
                </Link>
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}
