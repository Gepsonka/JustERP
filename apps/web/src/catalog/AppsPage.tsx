import {
  filterModules,
  moduleCategories,
  useI18n,
  useIsPlatformAdmin,
  useIsTenantAdmin,
} from "@justerp/engine";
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
import { LayoutGrid } from "lucide-react";
import { useState, type JSX } from "react";
import { Link, useOutletContext } from "react-router-dom";
import type { RuntimeModuleStatus } from "../engine/runtime.js";
import { useModuleCatalog } from "./useModules.js";

/**
 * Apps catalog grid (issue #84): search, category filter and the
 * apps-vs-all-modules toggle over `GET /api/v1/modules`. Every member
 * may browse; enabling and disabling happen on the detail page and need
 * the Tenant Admin role. Tenant admins reach this page from the sidebar
 * "Apps catalog" entry and the command palette.
 */
export function AppsPage(): JSX.Element {
  const { t } = useI18n();
  const catalog = useModuleCatalog();
  // The shell's loader: only whoever can act on a list it cannot read is told.
  const listError = useOutletContext<RuntimeModuleStatus | undefined>()?.listError ?? null;
  const tenantAdmin = useIsTenantAdmin();
  const platformAdmin = useIsPlatformAdmin();
  const [query, setQuery] = useState("");
  const [category, setCategory] = useState<string | null>(null);
  const [appsOnly, setAppsOnly] = useState(true);

  const modules = catalog.data ?? [];
  const visible = filterModules(modules, { query, category, appsOnly });

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">{t("catalog.apps.title")}</h1>
        <p className="mt-1 text-sm text-muted-foreground">{t("catalog.apps.description")}</p>
      </div>

      {listError !== null && (tenantAdmin || platformAdmin) ? (
        <div role="alert" className="flex flex-col gap-1 text-sm">
          <p>{t("catalog.apps.modules_unread")}</p>
          <p className="break-words text-muted-foreground">{listError.message}</p>
        </div>
      ) : null}

      <div className="flex flex-col gap-4 sm:flex-row sm:flex-wrap sm:items-end">
        <div className="flex w-full max-w-sm flex-col gap-1.5">
          <Label htmlFor="apps-search">{t("catalog.apps.search_label")}</Label>
          <Input
            id="apps-search"
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder={t("catalog.apps.search_placeholder")}
            autoComplete="off"
          />
        </div>
        <div className="flex w-full max-w-60 flex-col gap-1.5">
          <Label htmlFor="apps-category">{t("catalog.apps.category_label")}</Label>
          <Select
            value={category ?? "__all"}
            onValueChange={(value) => setCategory(value === "__all" ? null : value)}
          >
            <SelectTrigger id="apps-category">
              <SelectValue placeholder={t("catalog.apps.all_categories")} />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="__all">{t("catalog.apps.all_categories")}</SelectItem>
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
            <Label htmlFor="apps-only">{t("catalog.apps.apps_only")}</Label>
            <p id="apps-only-hint" className="text-xs text-muted-foreground">
              {t("catalog.apps.apps_only_hint")}
            </p>
          </div>
        </div>
      </div>

      {catalog.isPending ? (
        <div
          role="status"
          aria-label={t("catalog.apps.loading_label")}
          className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3"
        >
          {[0, 1, 2, 3, 4, 5].map((index) => (
            <Skeleton key={index} className="h-36 w-full" />
          ))}
        </div>
      ) : catalog.isError ? (
        <div role="alert" className="flex flex-col gap-2 text-sm">
          <p>{t("catalog.apps.load_failed")}</p>
          <p className="text-muted-foreground">
            {catalog.error instanceof Error
              ? catalog.error.message
              : t("catalog.apps.unknown_error")}
          </p>
          <button
            type="button"
            onClick={() => void catalog.refetch()}
            className="inline-flex min-h-[44px] items-center justify-center self-start rounded-md border border-input bg-background px-4 font-medium focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background"
          >
            {t("access.common.retry")}
          </button>
        </div>
      ) : visible.length === 0 ? (
        <p role="status" className="text-sm text-muted-foreground">
          {modules.length === 0 ? t("catalog.apps.empty_none") : t("catalog.apps.empty_search")}
        </p>
      ) : (
        <>
          <p role="status" className="text-sm text-muted-foreground">
            {t("catalog.apps.count", {
              count: visible.length,
              appsOnly,
            })}
          </p>
          <ul className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
            {visible.map((module) => (
              <li key={module.name}>
                <Link
                  to={`/apps/${module.name}`}
                  aria-label={t("catalog.apps.card_label", {
                    title: module.title,
                    state: t(
                      !module.installed
                        ? "catalog.apps.state_not_installed"
                        : module.enabled
                          ? "catalog.apps.state_enabled"
                          : "catalog.apps.state_disabled",
                    ),
                  })}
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
                          {module.category ?? t("catalog.apps.uncategorized")}
                        </CardDescription>
                      </div>
                      <Badge
                        className="ms-auto shrink-0"
                        variant={
                          module.enabled ? "default" : module.installed ? "secondary" : "outline"
                        }
                      >
                        {!module.installed
                          ? t("catalog.apps.state_not_installed")
                          : module.enabled
                            ? t("catalog.apps.state_enabled")
                            : t("catalog.apps.state_disabled")}
                      </Badge>
                    </CardHeader>
                    <CardContent>
                      <p className="line-clamp-2 text-sm text-muted-foreground">
                        {module.summary ?? t("catalog.apps.no_description")}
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
