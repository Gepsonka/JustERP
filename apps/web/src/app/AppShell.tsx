import {
  connectRecordPages,
  recordTitle,
  resourceKeys,
  Slot,
  useI18n,
  useIsTenantAdmin,
  useSessionStore,
  useUiStore,
  leaveSafely,
  type NavigationSection,
  setTimeZone,
} from "@justerp/engine";
import {
  Button,
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
  Icon,
  Sheet,
  SheetContent,
  SheetHeader,
  SheetTitle,
  Toaster,
  toast,
} from "@justerp/ui";
import { useQueryClient } from "@tanstack/react-query";
import {
  ChevronRight,
  CircleHelp,
  FolderDown,
  GitBranch,
  House,
  LayoutGrid,
  LogOut,
  Menu,
  Moon,
  Palette,
  Plus,
  Search,
  ShieldCheck,
  Store,
  Sun,
  User,
  Users,
} from "lucide-react";
import { useEffect, useRef, useState, type JSX } from "react";
import { Link, NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import { useModuleDetail } from "../catalog/useModules.js";
import { useFeaturesQuery } from "../engine/features.js";
import { useDocument, useEntityMeta } from "../engine/metadata.js";
import { useNavigation } from "../engine/navigation.js";
import { useRuntimeModules } from "../engine/runtime.js";
import { useBranding } from "../theme/branding.js";
import { useTenantTheme } from "../theme/tenantTheme.js";
import { syncThemeColor } from "../theme/themeColor.js";
import { getApi } from "./api.js";
import { useAuth } from "./auth.js";
import { CommandPalette } from "./CommandPalette.js";
import { NavigationGuard } from "./NavigationGuard.js";
import { recordPath } from "./recordPath.js";
import { SessionNotice } from "./SessionNotice.js";
import { TenantSwitcher, TenantSwitcherDialog } from "./TenantSwitcher.js";
import { useTenantMemberships } from "./useTenantMemberships.js";

type ThemeMode = "light" | "dark" | "system";

function currentTheme(): ThemeMode {
  const mode = document.documentElement.dataset.theme;
  return mode === "light" || mode === "dark" ? mode : "system";
}

/** Apply a mode to `<html data-theme>` and the offline cache. Never throws. */
function applyModeAttribute(next: ThemeMode): void {
  try {
    if (next === "system") {
      delete document.documentElement.dataset.theme;
      window.localStorage.removeItem("justerp-theme");
    } else {
      document.documentElement.dataset.theme = next;
      window.localStorage.setItem("justerp-theme", next);
    }
  } catch {
    // Private browsing: the attribute still applies for this session.
    if (next === "system") delete document.documentElement.dataset.theme;
    else document.documentElement.dataset.theme = next;
  }
  syncThemeColor();
}

/**
 * Pages outside the navigation response, for the phone title bar: their
 * breadcrumb is only "Home", which says nothing on its own.
 */
const PAGE_TITLES: readonly [path: string, key: string][] = [
  ["/app/profile", "shell.nav.profile"],
  ["/app/files", "shell.nav.files"],
  ["/app/admin/users", "shell.nav.users"],
  ["/app/admin/access", "shell.nav.access"],
  ["/app/admin/theme", "shell.nav.theme"],
  ["/app/admin/workflows", "shell.nav.workflows"],
];

/**
 * Shell theme mode (issue 109): the `localStorage` value paints
 * instantly (also before sign-in), then the caller's stored preference
 * (`GET /api/v1/meta/theme/mode`) wins; cycling persists both. A failed
 * request keeps the local mode — the toggle must never break the shell.
 */
function useThemeMode(): { mode: ThemeMode; cycle: () => void } {
  const tenantId = useSessionStore((state) => state.tenantId);
  const [mode, setMode] = useState<ThemeMode>(() => {
    try {
      const stored = window.localStorage.getItem("justerp-theme");
      if (stored === "light" || stored === "dark") {
        document.documentElement.dataset.theme = stored;
        return stored;
      }
    } catch {
      // Private browsing: fall through to the OS scheme.
    }
    return currentTheme();
  });
  useEffect(() => {
    if (tenantId === null) return;
    let cancelled = false;
    void getApi()
      .getThemeMode()
      .then(({ mode: stored }) => {
        if (cancelled) return;
        setMode(stored);
        applyModeAttribute(stored);
      })
      .catch(() => {
        // Offline: the cached (or OS) mode stays in place.
      });
    return () => {
      cancelled = true;
    };
  }, [tenantId]);
  function cycle(): void {
    const next: ThemeMode = mode === "light" ? "dark" : mode === "dark" ? "system" : "light";
    setMode(next);
    applyModeAttribute(next);
    void getApi()
      .putThemeMode(next)
      .catch(() => {
        // Offline: the local mode still applies; the server reconciles
        // on the next sign-in.
      });
  }
  return { mode, cycle };
}

function initials(email: string | null): string {
  if (email === null || email === "") return "–";
  const local = email.split("@")[0] ?? email;
  return local.slice(0, 2).toUpperCase();
}

/**
 * Best-effort shell breadcrumb from the navigation entries. On a record
 * page the last crumb is the record title (title field, falling back to the
 * naming-series `name`), resolved through the same cached document query
 * the form view uses, so no extra network request happens.
 */
function useCrumbs(): { label: string; path: string | null }[] {
  const location = useLocation();
  const navigation = useNavigation();
  const { t } = useI18n();
  const entries = navigation.data?.entries ?? [];
  const match = entries
    .filter(
      (entry) => location.pathname === entry.path || location.pathname.startsWith(`${entry.path}/`),
    )
    .sort((a, b) => b.path.length - a.path.length)[0];
  const rest = match === undefined ? "" : location.pathname.slice(match.path.length);
  const docId = rest !== "" && rest !== "/new" && rest.startsWith("/") ? rest.slice(1) : null;
  const docEntity = match !== undefined && docId !== null ? match.path.replace(/^\/app\//, "") : "";
  // Unconditional: both queries stay disabled until a record page matches.
  // The Apps catalog branches below must stay after these hooks — an
  // earlier return would change the hook order between routes (#84).
  const metaQuery = useEntityMeta(docEntity);
  const docQuery = useDocument(docEntity, docId);
  // Module title for the detail crumb: disabled everywhere except
  // /apps/:name, and the detail page shares the cached query, so this
  // adds no request. It must stay with the hooks above — any branch
  // between hook calls changes the hook order between routes (#84).
  const appName = /^\/apps\/([^/]+)$/.exec(location.pathname)?.[1];
  const moduleQuery = useModuleDetail(appName ?? "");
  // The Apps catalog (issue #84) is a static shell entry, not a
  // navigation response entry, so it gets its own crumbs.
  if (location.pathname === "/apps") {
    return [
      { label: t("shell.nav.home"), path: "/" },
      { label: t("shell.nav.apps_catalog"), path: null },
    ];
  }
  if (appName !== undefined) {
    return [
      { label: t("shell.nav.home"), path: "/" },
      { label: t("shell.nav.apps_catalog"), path: "/apps" },
      { label: moduleQuery.data?.title ?? appName, path: null },
    ];
  }
  if (match === undefined)
    return [{ label: t("shell.nav.home"), path: location.pathname === "/" ? null : "/" }];
  const crumbs = [
    { label: t("shell.nav.home"), path: "/" },
    { label: match.section, path: null as string | null },
    { label: match.label, path: location.pathname === match.path ? null : match.path },
  ];
  if (rest === "/new") crumbs.push({ label: t("shell.nav.new"), path: null });
  else if (docId !== null) {
    const meta = metaQuery.data?.data;
    const doc = docQuery.data;
    const title =
      meta !== undefined && doc !== undefined
        ? (recordTitle(meta, doc) ?? t("shell.nav.record"))
        : t("shell.nav.record");
    crumbs.push({ label: title, path: null });
  }
  return crumbs;
}

/**
 * Production app shell (`ARCHITECTURE.md` §17.1): sidebar rail (sheet on
 * small screens), top bar with breadcrumb, command palette trigger and the
 * user menu; main outlet; Sonner toasts. `Cmd/Ctrl+K` opens the palette
 * from anywhere inside the shell.
 */
export function AppShell(): JSX.Element {
  const { email, signOut } = useAuth();
  const { t, direction } = useI18n();
  const navigate = useNavigate();
  const location = useLocation();
  const navigation = useNavigation();
  // Feature verdicts for `useFeature` / `<IfFeature>` gating (§9.12):
  // hidden, not broken, while they load.
  useFeaturesQuery();
  // Runtime frontend modules for this tenant (ARCHITECTURE.md §17.5
  // Phase 2): verified bundles register into the shared registry; a
  // failing bundle disables itself with a visible, logged reason.
  const runtimeModules = useRuntimeModules();
  const storeToasts = useUiStore((state) => state.toasts);
  const dismissToast = useUiStore((state) => state.dismissToast);
  const setPaletteOpen = useUiStore((state) => state.setCommandPaletteOpen);
  const { mode, cycle } = useThemeMode();
  const isTenantAdmin = useIsTenantAdmin();
  // Company context (issue 109): the caller's default company in this
  // tenant selects the company theme and brand layers. It rides on the
  // switcher's shared memberships query — one cache entry, no extra
  // boot request — so hermetic e2e setups keep working: their tenants
  // mock simply carries no default company.
  const tenantsQuery = useTenantMemberships();
  // Unknown memberships (still loading) stay `undefined` so the theme
  // loader waits instead of flashing the tenant theme first; a failed
  // memberships request resolves to the tenant theme (never silence the
  // theme for the rest of the page life); a known membership without a
  // company also resolves to the tenant theme.
  const membership = tenantsQuery.data?.find((member) => member.current);
  const companyId = tenantsQuery.isError
    ? null
    : membership === undefined
      ? undefined
      : (membership.default_company_id ?? null);
  useTenantTheme(companyId);
  // The person's time zone, else the company's; without any it is the device's.
  const known = tenantsQuery.data !== undefined;
  const memberZone = membership?.time_zone ?? null;
  useEffect(() => {
    if (known) setTimeZone(memberZone);
  }, [known, memberZone]);
  useEffect(() => () => setTimeZone(null), []);
  // Brand assets (issue 109): the company logo replaces the tenant
  // initials in the rail header, the favicon follows the same layering.
  const { logoUrl } = useBranding(companyId);
  // Small screens collapse the rail into a sheet so nothing is clipped at
  // 375px (the old header overflowed: sign-out unreachable).
  const [menuOpen, setMenuOpen] = useState(false);
  const [tenantOpen, setTenantOpen] = useState(false);
  const shownToastIds = useRef(new Set<string>());

  // A module's page made something and cannot tell what: lead to it.
  const queryClient = useQueryClient();
  useEffect(() => {
    connectRecordPages(({ entity, id }) => {
      void queryClient.invalidateQueries({ queryKey: resourceKeys.all });
      void navigate(recordPath(entity, id));
    });
    return () => connectRecordPages(null);
  }, [navigate, queryClient]);

  // Bridge the engine toast store into Sonner: Sonner owns display and
  // auto-dismiss; the store stays the single push API (widgets, switcher).
  useEffect(() => {
    for (const item of storeToasts) {
      if (shownToastIds.current.has(item.id)) continue;
      shownToastIds.current.add(item.id);
      const options = {
        ...(item.description !== undefined ? { description: item.description } : {}),
        ...(item.stays === true ? { duration: Infinity, closeButton: true } : {}),
      };
      if (item.variant === "success") toast.success(item.title, options);
      else if (item.variant === "error") toast.error(item.title, options);
      else toast(item.title, options);
      dismissToast(item.id);
    }
  }, [storeToasts, dismissToast]);

  useEffect(() => {
    function onKey(event: KeyboardEvent): void {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        setPaletteOpen(true);
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [setPaletteOpen]);

  function onSignOut(): void {
    setMenuOpen(false);
    leaveSafely(() => {
      void signOut().then(() =>
        // Keep the original path so sign-in can return to it.
        navigate("/login", { replace: true, state: { from: location.pathname } }),
      );
    });
  }

  const crumbs = useCrumbs();
  // Entity list pages offer a New shortcut in the mobile bar. Settings
  // pages (`/app/settings/...`) have no list route, so they never
  // count as one — without this the bar would link `/app/settings/new`.
  const listEntity =
    location.pathname === "/app/settings" || location.pathname.startsWith("/app/settings/")
      ? null
      : (/^\/app\/([^/]+)$/.exec(location.pathname)?.[1] ?? null);

  const pageTitle = PAGE_TITLES.find(
    ([path]) => location.pathname === path || location.pathname.startsWith(`${path}/`),
  );
  // A page neither list knows gets the app's name, never a wrong "Home".
  const onlyHome = crumbs.length === 1 && location.pathname !== "/";
  const isRecordPage = /^\/app\/(?!settings\/|admin\/)[^/]+\/[^/]+$/.test(location.pathname);
  const mobileTitle =
    pageTitle !== undefined
      ? t(pageTitle[1])
      : onlyHome
        ? "JustERP"
        : isRecordPage
          ? // The record's own title is the heading right below.
            (crumbs.at(-2)?.label ?? "JustERP")
          : (crumbs.at(-1)?.label ?? "JustERP");
  const themeLabel = t("shell.nav.theme_toggle_current", {
    mode: t(`shell.nav.theme_mode_${mode}`),
  });

  function openTenantSwitcher(): void {
    setMenuOpen(false);
    setTenantOpen(true);
  }

  const rail = (inDrawer: boolean): JSX.Element => (
    <RailBody
      status={navigation.isPending ? "loading" : navigation.isError ? "error" : "ready"}
      error={navigation.error instanceof Error ? navigation.error.message : null}
      sections={navigation.data?.sections ?? []}
      settingsSections={navigation.data?.settingsSections ?? []}
      showAppsCatalog={isTenantAdmin}
      currentPath={location.pathname}
      onNavigate={() => setMenuOpen(false)}
      onRetry={() => void navigation.refetch()}
      header={<TenantSwitcher onOpen={openTenantSwitcher} logoUrl={logoUrl} />}
      footer={
        <RailFooter
          email={email}
          isTenantAdmin={isTenantAdmin}
          onNavigate={() => setMenuOpen(false)}
          onSignOut={onSignOut}
          onSwitchTenant={openTenantSwitcher}
          drawerItems={
            inDrawer ? (
              <DrawerItems
                isTenantAdmin={isTenantAdmin}
                themeLabel={themeLabel}
                dark={mode === "dark"}
                onToggleTheme={cycle}
                onNavigate={() => setMenuOpen(false)}
              />
            ) : null
          }
        />
      }
    />
  );

  return (
    <div className="flex min-h-screen flex-col bg-background text-foreground [--shell-bottom:calc(3.5rem+env(safe-area-inset-bottom))] md:[--shell-bottom:0px]">
      {/* Desktop top bar: breadcrumb, palette trigger, controls. */}
      <header className="hidden h-14 items-center justify-between gap-4 border-b border-border bg-card px-4 md:flex">
        {/* `overflow-hidden` is the backstop: the current page never
            truncates, so an extreme title clips here instead of scrolling
            the page. Middle crumbs (`max-w-32 truncate`) ellipsis first. */}
        <nav aria-label={t("shell.nav.breadcrumb")} className="min-w-0 overflow-hidden">
          <ol className="flex min-w-0 items-center gap-1 text-sm">
            {crumbs.map((crumb, index) => (
              // eslint-disable-next-line react/no-array-index-key -- positional list without a stable id; items are never reordered
              <li key={`${crumb.label}-${index}`} className="flex min-w-0 items-center gap-1">
                {index > 0 && (
                  <ChevronRight
                    className="size-4 shrink-0 text-muted-foreground"
                    aria-hidden="true"
                  />
                )}
                {crumb.path !== null && index < crumbs.length - 1 ? (
                  <Link
                    to={crumb.path}
                    className="max-w-32 truncate text-muted-foreground hover:text-foreground"
                  >
                    {crumb.label}
                  </Link>
                ) : (
                  <span
                    aria-current={index === crumbs.length - 1 ? "page" : undefined}
                    className={
                      // The current page is never truncated; when space runs
                      // short the middle crumbs ellipsis first.
                      index === crumbs.length - 1
                        ? "shrink-0 font-medium"
                        : "max-w-32 truncate text-muted-foreground"
                    }
                  >
                    {crumb.label}
                  </span>
                )}
              </li>
            ))}
          </ol>
        </nav>
        <button
          type="button"
          aria-label={t("shell.nav.open_palette")}
          onClick={() => setPaletteOpen(true)}
          className="flex h-9 w-full max-w-[520px] items-center gap-2 rounded-md border border-input bg-muted px-3 text-sm text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background"
        >
          <Search className="size-4 shrink-0" aria-hidden="true" />
          <span className="flex-1 truncate text-start">{t("shell.nav.search_placeholder")}</span>
          <kbd className="rounded-sm border border-border bg-background px-1.5 text-xs">⌘K</kbd>
        </button>
        <div className="flex shrink-0 items-center gap-1">
          {/* Module header actions: the notifications module contributes its
              bell here through `app.header.actions`; an empty slot renders
              nothing, so a build without the module shows no bell and makes
              no inbox request. */}
          <Slot name="app.header.actions" />
          <button
            type="button"
            aria-label={t("shell.nav.help")}
            title={t("shell.nav.help")}
            onClick={() => toast(t("shell.nav.help_unavailable"))}
            className="inline-flex min-h-[44px] min-w-[44px] items-center justify-center rounded-md text-muted-foreground hover:bg-accent hover:text-accent-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background"
          >
            <CircleHelp className="size-4" aria-hidden="true" />
          </button>
          <button
            type="button"
            aria-label={themeLabel}
            title={t("shell.nav.theme_toggle_title")}
            onClick={cycle}
            className="inline-flex min-h-[44px] min-w-[44px] items-center justify-center rounded-md text-muted-foreground hover:bg-accent hover:text-accent-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background"
          >
            {mode === "dark" ? (
              <Sun className="size-4" aria-hidden="true" />
            ) : (
              <Moon className="size-4" aria-hidden="true" />
            )}
          </button>
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <button
                type="button"
                aria-label={
                  email !== null
                    ? t("shell.nav.user_menu_email", { email })
                    : t("shell.nav.user_menu")
                }
                className="ms-1 inline-flex min-h-[44px] min-w-[44px] items-center justify-center rounded-md focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background"
              >
                <span
                  aria-hidden="true"
                  className="flex size-8 items-center justify-center rounded-full bg-primary text-xs font-semibold text-primary-foreground"
                >
                  {initials(email)}
                </span>
              </button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              {email !== null && (
                <>
                  <DropdownMenuLabel className="max-w-64 truncate">{email}</DropdownMenuLabel>
                  <DropdownMenuSeparator />
                </>
              )}
              <DropdownMenuItem onSelect={() => setTenantOpen(true)}>
                {t("shell.nav.switch_tenant")}
              </DropdownMenuItem>
              <DropdownMenuItem onSelect={() => navigate("/app/profile")}>
                <User className="size-4" aria-hidden="true" />
                {t("shell.nav.profile")}
              </DropdownMenuItem>
              <DropdownMenuItem onSelect={() => navigate("/app/files")}>
                <FolderDown className="size-4" aria-hidden="true" />
                {t("shell.nav.files")}
              </DropdownMenuItem>
              {isTenantAdmin ? (
                <DropdownMenuItem onSelect={() => navigate("/app/admin/users")}>
                  <Users className="size-4" aria-hidden="true" />
                  {t("shell.nav.users")}
                </DropdownMenuItem>
              ) : null}
              {isTenantAdmin ? (
                <DropdownMenuItem onSelect={() => navigate("/app/admin/access")}>
                  <ShieldCheck className="size-4" aria-hidden="true" />
                  {t("shell.nav.access")}
                </DropdownMenuItem>
              ) : null}
              {isTenantAdmin ? (
                <DropdownMenuItem onSelect={() => navigate("/app/admin/theme")}>
                  <Palette className="size-4" aria-hidden="true" />
                  {t("shell.nav.theme")}
                </DropdownMenuItem>
              ) : null}
              {isTenantAdmin ? (
                <DropdownMenuItem onSelect={() => navigate("/app/admin/workflows")}>
                  <GitBranch className="size-4" aria-hidden="true" />
                  {t("shell.nav.workflows")}
                </DropdownMenuItem>
              ) : null}
              <DropdownMenuItem onSelect={onSignOut}>
                <LogOut className="size-4" aria-hidden="true" />
                {t("shell.nav.sign_out")}
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      </header>

      {/* Mobile top bar: menu, title, search, New shortcut. */}
      <header className="sticky top-0 z-30 box-content [@media(max-height:30rem)]:static flex h-14 items-center gap-1 border-b border-border bg-card px-2 pt-[env(safe-area-inset-top)] md:hidden">
        <button
          type="button"
          aria-label={t("shell.nav.open_menu")}
          onClick={() => setMenuOpen(true)}
          className="inline-flex min-h-[44px] min-w-[44px] items-center justify-center rounded-md focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background"
        >
          <Menu className="size-5" aria-hidden="true" />
        </button>
        <span className="min-w-0 flex-1 truncate text-base font-semibold">{mobileTitle}</span>
        <button
          type="button"
          aria-label={t("shell.nav.search")}
          onClick={() => setPaletteOpen(true)}
          className="inline-flex min-h-[44px] min-w-[44px] items-center justify-center rounded-md focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background"
        >
          <Search className="size-5" aria-hidden="true" />
        </button>
        {listEntity !== null && (
          <Link
            to={`/app/${listEntity}/new`}
            aria-label={t("shell.nav.new_record", {
              entity: listEntity.split(".").at(-1) ?? listEntity,
            })}
            className="inline-flex min-h-[44px] min-w-[44px] items-center justify-center rounded-md bg-primary text-primary-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background"
          >
            <Plus className="size-5" aria-hidden="true" />
          </Link>
        )}
      </header>

      <SessionNotice />

      <div className="flex flex-1 flex-col md:flex-row">
        {/* Desktop rail: near-black in both themes via the sidebar tokens. */}
        <nav
          aria-label={t("shell.nav.primary")}
          className="hidden w-60 shrink-0 flex-col bg-sidebar text-sidebar-foreground md:flex"
        >
          {rail(false)}
        </nav>
        <main className="mx-auto w-full max-w-7xl min-w-0 flex-1 p-4 md:p-8">
          <Outlet context={runtimeModules} />
        </main>
      </div>

      {/* Mobile rail sheet + bottom tab bar. */}
      <Sheet open={menuOpen} onOpenChange={setMenuOpen}>
        <SheetContent
          side={direction === "rtl" ? "right" : "left"}
          aria-label={t("shell.nav.header_menu")}
          className="flex w-[322px] max-w-[calc(100vw-3rem)] flex-col gap-0 overflow-y-auto overscroll-contain bg-sidebar pb-[max(1.5rem,env(safe-area-inset-bottom))] pt-[max(1.5rem,env(safe-area-inset-top))] text-sidebar-foreground"
        >
          <SheetHeader>
            <SheetTitle className="sr-only">{t("shell.nav.header_menu")}</SheetTitle>
          </SheetHeader>
          <button
            type="button"
            // Speech input goes by the words on the button.
            aria-label={`${t("shell.nav.search_placeholder")} (${t("shell.nav.open_palette")})`}
            onClick={() => {
              setMenuOpen(false);
              setPaletteOpen(true);
            }}
            className="mb-2 mt-6 flex min-h-[44px] w-full shrink-0 items-center gap-2 rounded-md bg-sidebar-accent px-3 text-sm text-sidebar-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          >
            <Search className="size-4 shrink-0" aria-hidden="true" />
            <span className="flex-1 truncate text-start">{t("shell.nav.search_placeholder")}</span>
            <kbd
              aria-hidden="true"
              className="rounded-md border border-sidebar-border px-1 text-xs"
            >
              ⌘K
            </kbd>
          </button>
          {rail(true)}
        </SheetContent>
      </Sheet>
      <nav
        aria-label={t("shell.nav.mobile")}
        className="sticky bottom-0 z-30 flex h-[var(--shell-bottom)] border-t border-border bg-card pb-[env(safe-area-inset-bottom)] md:hidden"
      >
        <Link
          to="/"
          className="flex min-h-[44px] min-w-0 flex-1 flex-col items-center justify-center gap-0.5 text-xs text-muted-foreground"
        >
          <House className="size-5" aria-hidden="true" />
          <span className="max-w-full truncate">{t("shell.nav.mobile_home")}</span>
        </Link>
        <button
          type="button"
          onClick={() => setMenuOpen(true)}
          className="flex min-h-[44px] min-w-0 flex-1 flex-col items-center justify-center gap-0.5 text-xs text-muted-foreground"
        >
          <LayoutGrid className="size-5" aria-hidden="true" />
          <span className="max-w-full truncate">{t("shell.nav.mobile_apps")}</span>
        </button>
        <button
          type="button"
          onClick={() => setPaletteOpen(true)}
          className="flex min-h-[44px] min-w-0 flex-1 flex-col items-center justify-center gap-0.5 text-xs text-muted-foreground"
        >
          <Search className="size-5" aria-hidden="true" />
          <span className="max-w-full truncate">{t("shell.nav.mobile_search")}</span>
        </button>
        <Slot name="app.mobile.tabs" />
        <button
          type="button"
          onClick={() => setMenuOpen(true)}
          className="flex min-h-[44px] min-w-0 flex-1 flex-col items-center justify-center gap-0.5 text-xs text-muted-foreground"
        >
          <span
            aria-hidden="true"
            className="flex size-5 items-center justify-center rounded-full bg-primary text-[10px] font-semibold text-primary-foreground"
          >
            {initials(email)}
          </span>
          <span className="max-w-full truncate">{t("shell.nav.mobile_me")}</span>
        </button>
      </nav>

      <TenantSwitcherDialog open={tenantOpen} onOpenChange={setTenantOpen} />
      <CommandPalette />
      <NavigationGuard />
      <Toaster
        position="bottom-right"
        closeLabel={t("shell.nav.close_message")}
        mobileOffset={{ bottom: "calc(var(--shell-bottom) + var(--form-action-bar, 0px) + 1rem)" }}
      />
    </div>
  );
}

interface RailBodyProps {
  status: "loading" | "error" | "ready";
  error: string | null;
  sections: NavigationSection[];
  /** Singleton settings entries grouped by app (issue 180). */
  settingsSections: NavigationSection[];
  /** Tenant admins browse the module catalog (issue #84). */
  showAppsCatalog: boolean;
  currentPath: string;
  onNavigate: () => void;
  onRetry: () => void;
  header: JSX.Element;
  footer: JSX.Element;
}

/**
 * One collapsible sidebar group (an app under Apps, or an app under
 * Settings): the group link expands on active, the entries indent with
 * the rail's border-l treatment. Shared by both areas so the Settings
 * area speaks the same visual language as Apps.
 */
function RailSectionGroup({
  section,
  expanded,
  onNavigate,
}: {
  section: NavigationSection;
  expanded: boolean;
  onNavigate: () => void;
}): JSX.Element {
  return (
    <li key={section.name}>
      <NavLink
        to={section.items[0]?.path ?? "/"}
        aria-expanded={expanded}
        onClick={onNavigate}
        className={({ isActive }) =>
          `flex min-h-[44px] items-center gap-2 rounded-md px-3 text-sm md:min-h-0 md:py-2 ${
            isActive || expanded
              ? "bg-sidebar-accent text-sidebar-accent-foreground"
              : "text-sidebar-foreground hover:bg-sidebar-accent hover:text-sidebar-accent-foreground"
          }`
        }
      >
        <LayoutGrid className="size-4 shrink-0" aria-hidden="true" />
        <span className="flex-1 truncate">{section.name}</span>
        <ChevronRight
          className={`size-4 shrink-0 transition-transform ${expanded ? "rotate-90" : "rtl:rotate-180"}`}
          aria-hidden="true"
        />
      </NavLink>
      {expanded && (
        <ul className="mb-1 ms-5 mt-1 flex flex-col gap-0.5 border-s border-sidebar-border ps-2">
          {section.items.map((item) => (
            <li key={item.path}>
              <NavLink
                to={item.path}
                onClick={onNavigate}
                className={({ isActive }) =>
                  `flex min-h-[44px] items-center gap-2 rounded-md px-3 text-sm md:min-h-0 md:py-1.5 ${
                    isActive
                      ? "bg-sidebar-accent text-sidebar-accent-foreground"
                      : "text-sidebar-foreground hover:bg-sidebar-accent hover:text-sidebar-accent-foreground"
                  }`
                }
              >
                {item.icon ? <Icon name={item.icon} className="size-4 shrink-0" /> : null}
                <span className="flex-1 truncate">{item.label}</span>
              </NavLink>
            </li>
          ))}
        </ul>
      )}
    </li>
  );
}

/** Rail content shared by the desktop rail and the mobile sheet. */
function RailBody({
  status,
  error,
  sections,
  settingsSections,
  showAppsCatalog,
  currentPath,
  onNavigate,
  onRetry,
  header,
  footer,
}: RailBodyProps): JSX.Element {
  const { t } = useI18n();
  if (status === "loading") {
    return (
      <div className="flex flex-1 flex-col p-3">
        {header}
        <p role="status" className="p-3 text-sm text-sidebar-foreground">
          {t("shell.nav.loading")}
        </p>
        <div className="mt-auto">{footer}</div>
      </div>
    );
  }
  // The 403 branch surfaces the server's `forbidden` title (notably which
  // role/permission is missing); the shell never renders an empty sidebar
  // for an error it could explain.
  if (status === "error") {
    return (
      <div className="flex flex-1 flex-col p-3">
        {header}
        <div role="alert" className="p-3 text-sm text-sidebar-foreground">
          <p>{t("shell.nav.load_failed")}</p>
          {error !== null && <p>{error}</p>}
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={onRetry}
            className="mt-2 border-sidebar-border text-sidebar-foreground"
          >
            {t("shell.nav.retry")}
          </Button>
        </div>
        <div className="mt-auto">{footer}</div>
      </div>
    );
  }
  if (sections.length === 0 && settingsSections.length === 0) {
    return (
      <div className="flex flex-1 flex-col p-3">
        {header}
        <p role="status" className="p-3 text-sm text-sidebar-foreground">
          {t("shell.nav.empty")}
        </p>
        <div className="mt-auto">{footer}</div>
      </div>
    );
  }
  const activeSection = sections.find((section) =>
    section.items.some(
      (item) => currentPath === item.path || currentPath.startsWith(`${item.path}/`),
    ),
  )?.name;
  const activeSettingsSection = settingsSections.find((section) =>
    section.items.some(
      (item) => currentPath === item.path || currentPath.startsWith(`${item.path}/`),
    ),
  )?.name;
  return (
    <div className="flex min-h-0 flex-1 flex-col gap-1 p-3 max-md:flex-none max-md:px-0">
      {header}
      <NavLink
        to="/"
        end
        onClick={onNavigate}
        className={({ isActive }) =>
          `mt-2 flex min-h-[44px] items-center gap-2 rounded-md px-3 text-sm md:min-h-0 md:py-2 ${
            isActive
              ? "bg-sidebar-accent text-sidebar-accent-foreground"
              : "text-sidebar-foreground hover:bg-sidebar-accent hover:text-sidebar-accent-foreground"
          }`
        }
      >
        <House className="size-4 shrink-0" aria-hidden="true" />
        {t("shell.nav.home")}
      </NavLink>
      {showAppsCatalog && (
        <NavLink
          to="/apps"
          onClick={onNavigate}
          className={({ isActive }) =>
            `flex min-h-[44px] items-center gap-2 rounded-md px-3 text-sm md:min-h-0 md:py-2 ${
              isActive
                ? "bg-sidebar-accent text-sidebar-accent-foreground"
                : "text-sidebar-foreground hover:bg-sidebar-accent hover:text-sidebar-accent-foreground"
            }`
          }
        >
          <Store className="size-4 shrink-0" aria-hidden="true" />
          {t("shell.nav.apps_catalog")}
        </NavLink>
      )}
      {/* NB: `text-sidebar-foreground/70` generates nothing: Tailwind 3 drops
          opacity modifiers on var-based token colors, so the `opacity-70`
          utility carries the dimming instead. */}
      <p className="px-3 pb-1 pt-3 text-xs font-semibold uppercase tracking-wide text-sidebar-foreground opacity-70">
        {t("shell.nav.apps")}
      </p>
      <ul className="flex min-h-0 flex-col gap-1 overflow-y-auto max-md:overflow-visible">
        {sections.map((section) => (
          <RailSectionGroup
            key={section.name}
            section={section}
            expanded={section.name === (activeSection ?? sections[0]?.name)}
            onNavigate={onNavigate}
          />
        ))}
      </ul>
      {settingsSections.length > 0 && (
        <>
          <p className="px-3 pb-1 pt-3 text-xs font-semibold uppercase tracking-wide text-sidebar-foreground opacity-70">
            {t("shell.nav.settings")}
          </p>
          <ul className="flex flex-col gap-1">
            {settingsSections.map((section) => (
              <RailSectionGroup
                key={section.name}
                section={section}
                expanded={section.name === (activeSettingsSection ?? settingsSections[0]?.name)}
                onNavigate={onNavigate}
              />
            ))}
          </ul>
        </>
      )}
      <div className="mt-auto flex flex-col gap-1 pt-2">{footer}</div>
    </div>
  );
}

interface RailFooterProps {
  email: string | null;
  isTenantAdmin: boolean;
  onNavigate: () => void;
  onSignOut: () => void;
  onSwitchTenant: () => void;
  /** Entries only the phone drawer shows (the desktop header has them). */
  drawerItems: JSX.Element | null;
}

const RAIL_ITEM_CLASSES =
  "flex min-h-[44px] items-center gap-2 rounded-md px-3 text-sm text-sidebar-foreground hover:bg-sidebar-accent hover:text-sidebar-accent-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring";

interface DrawerItemsProps {
  isTenantAdmin: boolean;
  themeLabel: string;
  dark: boolean;
  onToggleTheme: () => void;
  onNavigate: () => void;
}

/** What wide screens keep in the header: administration pages and the theme toggle. */
function DrawerItems({
  isTenantAdmin,
  themeLabel,
  dark,
  onToggleTheme,
  onNavigate,
}: DrawerItemsProps): JSX.Element {
  const { t } = useI18n();
  return (
    <>
      {isTenantAdmin ? (
        <>
          <NavLink to="/app/admin/access" onClick={onNavigate} className={RAIL_ITEM_CLASSES}>
            <ShieldCheck className="size-4 shrink-0" aria-hidden="true" />
            {t("shell.nav.access")}
          </NavLink>
          <NavLink to="/app/admin/theme" onClick={onNavigate} className={RAIL_ITEM_CLASSES}>
            <Palette className="size-4 shrink-0" aria-hidden="true" />
            {t("shell.nav.theme")}
          </NavLink>
          <NavLink to="/app/admin/workflows" onClick={onNavigate} className={RAIL_ITEM_CLASSES}>
            <GitBranch className="size-4 shrink-0" aria-hidden="true" />
            {t("shell.nav.workflows")}
          </NavLink>
        </>
      ) : null}
      <button type="button" onClick={onToggleTheme} className={RAIL_ITEM_CLASSES}>
        {dark ? (
          <Sun className="size-4 shrink-0" aria-hidden="true" />
        ) : (
          <Moon className="size-4 shrink-0" aria-hidden="true" />
        )}
        {themeLabel}
      </button>
    </>
  );
}

/** Rail bottom: Apps, Profile, My files, Users (admins), drawer extras, divider, user row. */
function RailFooter({
  email,
  isTenantAdmin,
  onNavigate,
  onSignOut,
  drawerItems,
}: RailFooterProps): JSX.Element {
  const { t } = useI18n();
  return (
    <>
      <NavLink
        to="/"
        onClick={onNavigate}
        className="flex min-h-[44px] items-center gap-2 rounded-md px-3 text-sm text-sidebar-foreground hover:bg-sidebar-accent hover:text-sidebar-accent-foreground md:min-h-0 md:py-2"
      >
        <LayoutGrid className="size-4 shrink-0" aria-hidden="true" />
        {t("shell.nav.apps")}
      </NavLink>
      <NavLink
        to="/app/profile"
        onClick={onNavigate}
        className="flex min-h-[44px] items-center gap-2 rounded-md px-3 text-sm text-sidebar-foreground hover:bg-sidebar-accent hover:text-sidebar-accent-foreground md:min-h-0 md:py-2"
      >
        <User className="size-4 shrink-0" aria-hidden="true" />
        {t("shell.nav.profile")}
      </NavLink>
      <NavLink
        to="/app/files"
        onClick={onNavigate}
        className="flex min-h-[44px] items-center gap-2 rounded-md px-3 text-sm text-sidebar-foreground hover:bg-sidebar-accent hover:text-sidebar-accent-foreground md:min-h-0 md:py-2"
      >
        <FolderDown className="size-4 shrink-0" aria-hidden="true" />
        {t("shell.nav.files")}
      </NavLink>
      {isTenantAdmin ? (
        <NavLink
          to="/app/admin/users"
          onClick={onNavigate}
          className="flex min-h-[44px] items-center gap-2 rounded-md px-3 text-sm text-sidebar-foreground hover:bg-sidebar-accent hover:text-sidebar-accent-foreground md:min-h-0 md:py-2"
        >
          <Users className="size-4 shrink-0" aria-hidden="true" />
          {t("shell.nav.users")}
        </NavLink>
      ) : null}
      {drawerItems}
      <div aria-hidden="true" className="my-1 border-t border-sidebar-border" />
      <div className="flex items-center gap-2 px-1 py-1">
        <span
          aria-hidden="true"
          className="flex size-8 shrink-0 items-center justify-center rounded-full bg-primary text-xs font-semibold text-primary-foreground"
        >
          {initials(email)}
        </span>
        {email !== null ? (
          <span className="min-w-0 flex-1 truncate text-sm text-sidebar-foreground" title={email}>
            {email}
          </span>
        ) : (
          <span className="min-w-0 flex-1 truncate text-sm text-sidebar-foreground">
            {t("shell.nav.signed_out")}
          </span>
        )}
        <Button
          type="button"
          variant="ghost"
          size="sm"
          onClick={onSignOut}
          aria-label={t("shell.nav.sign_out")}
          title={t("shell.nav.sign_out")}
          className="shrink-0 text-sidebar-foreground hover:bg-sidebar-accent hover:text-sidebar-accent-foreground"
        >
          <LogOut className="size-4" aria-hidden="true" />
        </Button>
      </div>
    </>
  );
}
