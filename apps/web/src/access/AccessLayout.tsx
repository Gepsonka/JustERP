import type { JSX } from "react";
import { NavLink, Outlet } from "react-router-dom";
import { useIsTenantAdmin } from "@justerp/engine";
import { cn } from "@justerp/ui";

const TABS = [
  { to: "/app/admin/access/matrix", label: "Permission matrix" },
  { to: "/app/admin/access/roles", label: "Roles" },
  { to: "/app/admin/access/role-profiles", label: "Role profiles" },
  { to: "/app/admin/access/module-profiles", label: "Module profiles" },
  { to: "/app/admin/access/user-permissions", label: "User permissions" },
  { to: "/app/admin/access/inspector", label: "Inspector" },
];

/**
 * Admin area shell for role and access management (issue #92, slice 2):
 * tenant-admin gate with a clear 403 message, plus tab navigation across
 * the six tools. Non-admins see nothing — no tab, no data request.
 */
export function AccessLayout(): JSX.Element {
  const isAdmin = useIsTenantAdmin();
  if (!isAdmin) {
    return (
      <div className="p-4 md:p-6">
        <h1 className="text-xl font-semibold">Access management</h1>
        <p
          role="alert"
          aria-label="Access management unavailable"
          className="mt-2 text-sm text-muted-foreground"
        >
          Access management is limited to tenant admins (Tenant Admin, Administrator or
          System Manager). Ask an admin for access.
        </p>
      </div>
    );
  }
  return (
    <div className="flex flex-col gap-4 p-4 md:p-6">
      <div>
        <h1 className="text-xl font-semibold">Access management</h1>
        <p className="mt-1 max-w-prose text-sm text-muted-foreground">
          Roles, profiles, User Permissions, shares and the permission inspector. Changes
          apply on the next request and are written to the audit log.
        </p>
      </div>
      <nav aria-label="Access management" className="flex flex-wrap gap-1">
        {TABS.map((tab) => (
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
