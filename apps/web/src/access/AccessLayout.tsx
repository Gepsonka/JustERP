import { useI18n, useIsTenantAdmin } from "@justerp/engine";
import { cn } from "@justerp/ui";
import type { JSX } from "react";
import { NavLink, Outlet } from "react-router-dom";

/**
 * Admin area shell for role and access management (issue #92, slice 2):
 * tenant-admin gate with a clear 403 message, plus tab navigation across
 * the seven tools. Non-admins see nothing — no tab, no data request.
 */
export function AccessLayout(): JSX.Element {
  const isAdmin = useIsTenantAdmin();
  const { t } = useI18n();
  if (!isAdmin) {
    return (
      <div className="p-4 md:p-6">
        <h1 className="text-xl font-semibold">{t("access.layout.title")}</h1>
        <p
          role="alert"
          aria-label={t("access.layout.unavailable_label")}
          className="mt-2 text-sm text-muted-foreground"
        >
          {t("access.layout.unavailable")}
        </p>
      </div>
    );
  }
  return (
    <div className="flex flex-col gap-4 p-4 md:p-6">
      <div>
        <h1 className="text-xl font-semibold">{t("access.layout.title")}</h1>
        <p className="mt-1 max-w-prose text-sm text-muted-foreground">
          {t("access.layout.description")}
        </p>
      </div>
      <nav aria-label={t("access.layout.nav_label")} className="flex flex-wrap gap-1">
        {(
          [
            { to: "/app/admin/access/matrix", label: t("access.layout.tab_matrix") },
            { to: "/app/admin/access/roles", label: t("access.layout.tab_roles") },
            {
              to: "/app/admin/access/role-profiles",
              label: t("access.layout.tab_role_profiles"),
            },
            {
              to: "/app/admin/access/module-profiles",
              label: t("access.layout.tab_module_profiles"),
            },
            {
              to: "/app/admin/access/user-permissions",
              label: t("access.layout.tab_user_permissions"),
            },
            {
              to: "/app/admin/access/service-accounts",
              label: t("access.layout.tab_service_accounts"),
            },
            { to: "/app/admin/access/inspector", label: t("access.layout.tab_inspector") },
          ] as const
        ).map((tab) => (
          <NavLink
            key={tab.to}
            to={tab.to}
            className={({ isActive }) =>
              cn(
                "inline-flex min-h-[44px] items-center rounded-md px-3 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2",
                isActive
                  ? "bg-primary font-medium text-primary-foreground"
                  : "text-muted-foreground hover:bg-accent hover:text-accent-foreground",
              )
            }
          >
            {tab.label}
          </NavLink>
        ))}
      </nav>
      <Outlet />
    </div>
  );
}
