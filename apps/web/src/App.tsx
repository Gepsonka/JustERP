import {
  frontendRegistry,
  ModuleTexts,
  useSessionStore,
  type FrontendRoute,
} from "@justerp/engine";
import { ErrorBoundary } from "@justerp/ui";
import { type JSX, type ReactNode, useMemo, useState, useSyncExternalStore } from "react";
import {
  createBrowserRouter,
  Navigate,
  Route,
  RouterProvider,
  Routes,
  useRouteError,
} from "react-router-dom";
import { AccessLayout } from "./access/AccessLayout.js";
import { InspectorPage } from "./access/InspectorPage.js";
import { MatrixPage } from "./access/MatrixPage.js";
import { ModuleProfilesPage } from "./access/ModuleProfilesPage.js";
import { RoleProfilesPage } from "./access/RoleProfilesPage.js";
import { RolesPage } from "./access/RolesPage.js";
import { ServiceAccountsPage } from "./access/ServiceAccountsPage.js";
import { UserPermissionsPage } from "./access/UserPermissionsPage.js";
import { AppShell } from "./app/AppShell.js";
import { AuthProvider, RequireAuth } from "./app/auth.js";
import { HomePage } from "./app/HomePage.js";
import { LoginPage } from "./app/LoginPage.js";
import { reportError } from "./app/reportError.js";
import { ResetPasswordPage } from "./app/ResetPasswordPage.js";
import { AppErrorFallback, RouteBoundary } from "./app/RouteBoundary.js";
import { ModulePageLoading, UnknownPage } from "./app/UnknownPage.js";
import { AppDetailPage } from "./catalog/AppDetailPage.js";
import { AppsPage } from "./catalog/AppsPage.js";
import { useNavigation } from "./engine/navigation.js";
import { MyFilesPage } from "./files/MyFilesPage.js";
import { WidgetGallery } from "./gallery.js";
import { I18nSetup } from "./i18n/I18nSetup.js";
import { UpdatePrompt } from "./pwa/UpdatePrompt.js";
import { ThemeEditorPage } from "./theme/ThemeEditorPage.js";
import { AcceptInvitationPage } from "./users/AcceptInvitationPage.js";
import { ProfilePage } from "./users/ProfilePage.js";
import { UserDetailPage } from "./users/UserDetailPage.js";
import { UsersPage } from "./users/UsersPage.js";
import { FormPage, ListPage, SettingsPage } from "./views/pages.js";
import { WorkflowDesignerPage } from "./workflow/WorkflowDesignerPage.js";

/**
 * Module-contributed pages (`ARCHITECTURE.md` §17.4, issue #51).
 *
 * Every enabled module's routes, filtered by tenant enablement and
 * feature verdicts through the registry. Re-renders when navigation or
 * features land: before they do, every registered module reads as
 * enabled, and a module the tenant disabled unmounts its pages (the
 * `*` route takes over) — hidden, not broken (§9.12). Must be spread
 * as direct `<Route>` children of `<Routes>` (React Router rejects
 * wrapper components there), so callers map the result inline.
 */
export function useModuleRoutes(): FrontendRoute[] {
  // The registry version is the subscription signal; the route list derives.
  const version = useSyncExternalStore(frontendRegistry.subscribe, frontendRegistry.getVersion);
  return useMemo(
    () => frontendRegistry.getRoutes(),
    // eslint-disable-next-line react-hooks/exhaustive-deps -- version is the change signal
    [version],
  );
}

/**
 * A module's page, once the menu has said whether this person may use the module. Before that,
 * every module whose code is in reads as enabled, a blocked one too (issue 637).
 */
function AfterMenu({ children }: { children: ReactNode }): ReactNode {
  const tenantId = useSessionStore((state) => state.tenantId);
  const menu = useNavigation();
  // Once per company: a language switch asks for the menu anew, and must not take an open page
  // away, with what is typed in it.
  const [answeredFor, setAnsweredFor] = useState<string | null>(null);
  if (!menu.isPending && answeredFor !== tenantId) setAnsweredFor(tenantId);
  return menu.isPending && answeredFor !== tenantId ? <ModulePageLoading /> : children;
}

/** Route table without the browser router, so tests can mount it in memory. */
export function AppRoutes(): JSX.Element {
  const moduleRoutes = useModuleRoutes();
  return (
    <Routes>
      <Route
        path="/login"
        element={
          <RouteBoundary name="route:login">
            <LoginPage />
          </RouteBoundary>
        }
      />
      <Route
        path="/reset-password"
        element={
          <RouteBoundary name="route:reset-password">
            <ResetPasswordPage />
          </RouteBoundary>
        }
      />
      <Route
        path="/accept-invitation"
        element={
          <RouteBoundary name="route:accept-invitation">
            <AcceptInvitationPage />
          </RouteBoundary>
        }
      />
      <Route
        element={
          <RequireAuth>
            <AppShell />
          </RequireAuth>
        }
      >
        <Route
          path="/"
          element={
            <RouteBoundary name="route:home">
              <HomePage />
            </RouteBoundary>
          }
        />
        <Route
          path="/apps"
          element={
            <RouteBoundary name="route:apps">
              <AppsPage />
            </RouteBoundary>
          }
        />
        <Route
          path="/apps/:name"
          element={
            <RouteBoundary name="route:app-detail">
              <AppDetailPage />
            </RouteBoundary>
          }
        />
        <Route
          path="/app/settings/:entity"
          element={
            <RouteBoundary name="route:settings">
              <SettingsPage />
            </RouteBoundary>
          }
        />
        <Route
          path="/app/admin/theme"
          element={
            <RouteBoundary name="route:theme">
              <ThemeEditorPage />
            </RouteBoundary>
          }
        />
        <Route
          path="/app/admin/workflows"
          element={
            <RouteBoundary name="route:workflows">
              <WorkflowDesignerPage />
            </RouteBoundary>
          }
        />
        <Route
          path="/app/admin/workflows/:entity"
          element={
            <RouteBoundary name="route:workflow-detail">
              <WorkflowDesignerPage />
            </RouteBoundary>
          }
        />
        <Route
          path="/app/admin/users"
          element={
            <RouteBoundary name="route:users">
              <UsersPage />
            </RouteBoundary>
          }
        />
        <Route
          path="/app/admin/users/:id"
          element={
            <RouteBoundary name="route:user-detail">
              <UserDetailPage />
            </RouteBoundary>
          }
        />
        <Route
          path="/app/profile"
          element={
            <RouteBoundary name="route:profile">
              <ProfilePage />
            </RouteBoundary>
          }
        />
        <Route
          path="/app/files"
          element={
            <RouteBoundary name="route:files">
              <MyFilesPage />
            </RouteBoundary>
          }
        />
        <Route
          path="/app/admin/access"
          element={
            <RouteBoundary name="route:access">
              <AccessLayout />
            </RouteBoundary>
          }
        >
          <Route index element={<Navigate to="matrix" replace />} />
          <Route
            path="matrix"
            element={
              <RouteBoundary name="route:access-matrix">
                <MatrixPage />
              </RouteBoundary>
            }
          />
          <Route
            path="roles"
            element={
              <RouteBoundary name="route:access-roles">
                <RolesPage />
              </RouteBoundary>
            }
          />
          <Route
            path="role-profiles"
            element={
              <RouteBoundary name="route:access-role-profiles">
                <RoleProfilesPage />
              </RouteBoundary>
            }
          />
          <Route
            path="module-profiles"
            element={
              <RouteBoundary name="route:access-module-profiles">
                <ModuleProfilesPage />
              </RouteBoundary>
            }
          />
          <Route
            path="user-permissions"
            element={
              <RouteBoundary name="route:access-user-permissions">
                <UserPermissionsPage />
              </RouteBoundary>
            }
          />
          <Route
            path="service-accounts"
            element={
              <RouteBoundary name="route:access-service-accounts">
                <ServiceAccountsPage />
              </RouteBoundary>
            }
          />
          <Route
            path="inspector"
            element={
              <RouteBoundary name="route:access-inspector">
                <InspectorPage />
              </RouteBoundary>
            }
          />
        </Route>
        <Route
          path="/app/:entity"
          element={
            <RouteBoundary name="route:list">
              <ListPage />
            </RouteBoundary>
          }
        />
        <Route
          path="/app/:entity/new"
          element={
            <RouteBoundary name="route:form-new">
              <FormPage />
            </RouteBoundary>
          }
        />
        <Route
          path="/app/:entity/:id"
          element={
            <RouteBoundary name="route:form-detail">
              <FormPage />
            </RouteBoundary>
          }
        />
        {moduleRoutes.map((route) => (
          <Route
            key={route.path}
            path={route.path}
            element={
              <RouteBoundary name={`route:module:${route.path}`}>
                <AfterMenu>
                  <ModuleTexts
                    module={frontendRegistry.getRouteOwner(route.path)}
                    fallback={<ModulePageLoading />}
                  >
                    <route.component />
                  </ModuleTexts>
                </AfterMenu>
              </RouteBoundary>
            }
          />
        ))}
        {/* Inside the shell, which loads the run-time modules that may own the path. */}
        <Route
          path="*"
          element={
            <RouteBoundary name="route:not-found">
              <UnknownPage />
            </RouteBoundary>
          }
        />
      </Route>
    </Routes>
  );
}

/** Hands a crash above every route boundary on to the app's own fallback. */
function RethrowRouteError(): never {
  throw useRouteError();
}

/**
 * The browser router. A data router, because only that can hold back a
 * navigation while a form has unsaved input (`NavigationGuard`); the routes
 * themselves stay in {@link AppRoutes}, where modules add theirs.
 */
function AppRouter(): JSX.Element {
  const [router] = useState(() =>
    createBrowserRouter([{ path: "*", Component: AppRoutes, ErrorBoundary: RethrowRouteError }]),
  );
  return <RouterProvider router={router} />;
}

/**
 * App shell: auth session, metadata routes, and the `?gallery` widget
 * playground in dev. Real navigation lands in ticket #40.
 */
export function App(): JSX.Element {
  if (import.meta.env.DEV && window.location.search.includes("gallery")) {
    // The gallery's labels go through the i18n API like every screen.
    return (
      <AuthProvider>
        <I18nSetup>
          <WidgetGallery />
        </I18nSetup>
      </AuthProvider>
    );
  }
  // Last resort: the whole app crashed. The fallback offers a Reload —
  // per-route boundaries above handle everything below this line.
  return (
    <ErrorBoundary
      name="app"
      fallback={(props) => <AppErrorFallback {...props} />}
      onError={(error) => reportError(error, { boundary: "app" })}
    >
      <AuthProvider>
        <I18nSetup>
          <UpdatePrompt />
          <AppRouter />
        </I18nSetup>
      </AuthProvider>
    </ErrorBoundary>
  );
}
