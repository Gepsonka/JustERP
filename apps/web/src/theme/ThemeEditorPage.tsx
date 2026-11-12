import { useEffect, useMemo, useRef, useState } from "react";
import type { ChangeEvent, JSX } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError, useI18n, useIsTenantAdmin, useSessionStore } from "@justerp/engine";
import type { Branding, CompanyBranding } from "@justerp/engine";
import {
  Badge,
  Button,
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
  Input,
  Label,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
  ThemeError,
  checkContrast,
  resolveTheme,
  themeToCss,
  toast,
  type ContrastFailure,
  type Mode,
  type ResolvedTheme,
  type ThemeConfig,
  type ThemeIssue,
  type ThemeOverride,
} from "@justerp/ui";
import { Download, Info, RotateCcw, Save, TriangleAlert, Upload } from "lucide-react";
import baseThemeJson from "@justerp/ui/themes/justerp.theme.json";
import { getApi } from "../app/api.js";
import { applyTenantTheme, brandForTheme, writeCachedTheme } from "./tenantTheme.js";
import {
  SHADOW_PRESETS,
  applyShadowPreset,
  baseShadowKeys,
  draftFromServer,
  emptyDraft,
  perModeOf,
  suggestFix,
  toColorInput,
} from "./themeDraft.js";
import { mergeThemeLayers } from "@justerp/ui";

const BASE_THEME = baseThemeJson as ThemeConfig;

/** Style element carrying the draft CSS; after the tenant style, so it wins. */
const PREVIEW_STYLE_ID = "justerp-theme-preview";

/** Brand color tokens the editor exposes (issue 109, section 17.6). */
const COLOR_TOKENS = [
  "primary",
  "highlight",
  "sidebar",
  "success",
  "info",
  "warning",
  "destructive",
] as const;

const MODES: Mode[] = ["light", "dark"];

/** Corner-radius presets: Sharp / Balanced (= base) / Round. */
const RADIUS_PRESETS: { label: string; values: Record<string, string> | null }[] = [
  {
    label: "Sharp",
    values: {
      "radius-xs": "0px",
      "radius-sm": "2px",
      "radius-md": "2px",
      "radius-lg": "4px",
      "radius-xl": "6px",
    },
  },
  { label: "Balanced", values: null },
  {
    label: "Round",
    values: {
      "radius-xs": "4px",
      "radius-sm": "8px",
      "radius-md": "12px",
      "radius-lg": "16px",
      "radius-xl": "24px",
    },
  },
];

function failureLabel(
  failure: ContrastFailure,
  t: (key: string, args?: Record<string, unknown>) => string,
): string {
  const ratio = Math.round(failure.ratio * 100) / 100;
  return t("theme.contrast_failure", {
    mode: failure.mode,
    text: failure.text,
    on: failure.on,
    ratio,
    min: failure.min,
  });
}

function exportJson(draft: ThemeOverride): void {
  const blob = new Blob([JSON.stringify(draft, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = `${draft.id === "" ? "theme" : draft.id}.theme.json`;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(url);
}

/** {t("theme.live_preview")} of real components under the draft theme, in both modes. */
function ThemePreview({ brand }: { brand: string }): JSX.Element {
  const { t } = useI18n();
  return (
    <div className="grid gap-4 lg:grid-cols-2">
      {MODES.map((mode) => (
        <section
          key={mode}
          aria-label={t("theme.preview.mode_label", { mode })}
          data-theme={mode}
          data-brand={brand}
          className="rounded-lg border border-border bg-background p-4 text-foreground"
        >
          <h3 className="mb-3 text-sm font-semibold capitalize">
            {t("theme.preview.mode_heading", { mode })}
          </h3>
          <div className="flex flex-col gap-4">
            <div className="flex flex-wrap gap-2">
              <Button size="sm">{t("theme.preview.primary")}</Button>
              <Button size="sm" variant="secondary">
                {t("theme.preview.secondary")}
              </Button>
              <Button size="sm" variant="outline">
                {t("theme.preview.outline")}
              </Button>
              <Button size="sm" variant="destructive">
                {t("theme.preview.delete")}
              </Button>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <Badge>{t("theme.preview.badge_default")}</Badge>
              <Badge variant="secondary">{t("theme.preview.badge_secondary")}</Badge>
              <Badge variant="destructive">{t("theme.preview.badge_blocked")}</Badge>
              <Badge variant="outline">{t("theme.preview.badge_draft")}</Badge>
            </div>
            <div className="flex flex-col gap-2">
              <Label htmlFor={`preview-search-${mode}`}>{t("theme.preview.search")}</Label>
              <Input
                id={`preview-search-${mode}`}
                placeholder={t("theme.preview.search_placeholder")}
              />
            </div>
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>{t("theme.preview.col_record")}</TableHead>
                  <TableHead>{t("theme.preview.col_status")}</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                <TableRow>
                  <TableCell>{t("theme.preview.record1")}</TableCell>
                  <TableCell>{t("theme.preview.paid")}</TableCell>
                </TableRow>
                <TableRow>
                  <TableCell>{t("theme.preview.record2")}</TableCell>
                  <TableCell>{t("theme.preview.pending")}</TableCell>
                </TableRow>
              </TableBody>
            </Table>
            <Card className="border-destructive">
              <CardHeader className="flex flex-row items-center gap-2 space-y-0 pb-2">
                <Info className="size-4 text-destructive" aria-hidden="true" />
                <CardTitle className="text-sm">{t("theme.preview.overdue_title")}</CardTitle>
              </CardHeader>
              <CardContent>
                <CardDescription>{t("theme.preview.overdue_body")}</CardDescription>
              </CardContent>
            </Card>
            <div>
              <Dialog>
                <DialogTrigger asChild>
                  <Button size="sm" variant="outline">
                    {t("theme.preview.open_dialog")}
                  </Button>
                </DialogTrigger>
                <DialogContent>
                  <DialogHeader>
                    <DialogTitle>{t("theme.preview.confirm_title")}</DialogTitle>
                    <DialogDescription>{t("theme.preview.confirm_body")}</DialogDescription>
                  </DialogHeader>
                </DialogContent>
              </Dialog>
            </div>
            <p className="text-sm text-muted-foreground">
              {t("theme.preview.body_before")}
              <span className="text-foreground">{t("theme.preview.body_fg")}</span>
              {t("theme.preview.body_mid")}
              <span className="bg-muted px-1">{t("theme.preview.body_muted")}</span>
            </p>
          </div>
        </section>
      ))}
    </div>
  );
}

/**
 * Tenant theme editor (issue 109, section 17.6): brand color pickers,
 * corner-radius and elevation presets, live preview in both modes,
 * contrast warnings with one-click fixes, import/export, and save/reset
 * with one-click fixes, per-token reset, import/export. Save stays
 * disabled while any grammar or contrast rule fails — the server
 * re-validates with the same rules before persisting.
 *
 * Scope (issue 109, §8): the tenant theme applies to every company; a
 * company layer overrides it for that company's users only. The preview
 * merges the draft over the tenant theme, and the server validates the
 * same merged result, so both agree on what the company will see.
 */
export function ThemeEditorPage(): JSX.Element {
  const { t, language } = useI18n();
  const isAdmin = useIsTenantAdmin();
  const tenantId = useSessionStore((state) => state.tenantId);
  const queryClient = useQueryClient();
  const fileRef = useRef<HTMLInputElement>(null);
  const [companyId, setCompanyId] = useState<string | null>(null);
  const scopeKey = companyId ?? "tenant";
  const themeQuery = useQuery({
    queryKey: ["tenant-theme", "editor", scopeKey],
    queryFn: () => (companyId === null ? getApi().getTheme() : getApi().getCompanyTheme(companyId)),
    retry: false,
  });
  // Companies the admin can scope a layer to (Tenant Admins hold the
  // Company read grant; anyone else never reaches this page). A failed
  // list hides the scope picker instead of blocking the tenant editor.
  const companiesQuery = useQuery({
    queryKey: ["tenant-theme", "editor-companies"],
    queryFn: () => getApi().listDocuments("core.Company", { limit: 100, order_by: "name" }),
    enabled: isAdmin,
    retry: false,
    staleTime: 30_000,
  });
  const companies = useMemo(
    () =>
      (companiesQuery.data?.items ?? [])
        .map((item) => ({
          id: typeof item.id === "string" ? item.id : "",
          name:
            typeof item.company_name === "string" && item.company_name !== ""
              ? item.company_name
              : typeof item.name === "string"
                ? item.name
                : "",
        }))
        .filter((company) => company.id !== "" && company.name !== ""),
    [companiesQuery.data],
  );
  // Tenant layer the company preview merges over (tenant scope edits it
  // directly, so no second query there). Best-effort: a pending tenant
  // theme previews the draft alone until it arrives.
  const tenantThemeQuery = useQuery({
    queryKey: ["tenant-theme", "editor-tenant"],
    queryFn: () => getApi().getTheme(),
    enabled: isAdmin && companyId !== null,
    retry: false,
    staleTime: 30_000,
  });
  const tenantLayer = companyId === null ? null : (tenantThemeQuery.data?.data.override ?? null);
  // Brand assets (issue 109, §20): logo and favicon per scope, with the
  // tenant file as the company fallback. Uploads replace the previous
  // file; removing a company file restores the tenant one.
  const brandingQuery = useQuery<Branding | CompanyBranding>({
    queryKey: ["tenant-theme", "editor-branding", scopeKey],
    queryFn: (): Promise<Branding | CompanyBranding> =>
      companyId === null ? getApi().getBranding() : getApi().getCompanyBranding(companyId),
    enabled: isAdmin,
    retry: false,
    staleTime: 30_000,
  });
  const brandingData = brandingQuery.data ?? null;
  const companyBranding =
    companyId !== null && brandingData !== null && "company_id" in brandingData
      ? brandingData
      : null;
  const tenantBranding =
    brandingData !== null && !("company_id" in brandingData) ? brandingData : null;
  const effectiveLogo =
    companyBranding !== null
      ? (companyBranding.company.logo ?? companyBranding.tenant.logo)
      : (tenantBranding?.logo ?? null);
  const effectiveFavicon =
    companyBranding !== null
      ? (companyBranding.company.favicon ?? companyBranding.tenant.favicon)
      : (tenantBranding?.favicon ?? null);
  const assetMutation = useMutation({
    mutationFn: ({ kind, file }: { kind: "logo" | "favicon"; file: File }) =>
      companyId === null
        ? getApi().putBrandAsset(kind, file)
        : getApi().putCompanyBrandAsset(companyId, kind, file),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["tenant-theme", "editor-branding"] });
      void queryClient.invalidateQueries({ queryKey: ["branding"] });
      toast.success(t("theme.saved"));
    },
    onError: (error: unknown) => {
      toast.error(error instanceof ApiError ? error.message : t("theme.save_failed"));
    },
  });
  const assetRemoval = useMutation({
    mutationFn: (kind: "logo" | "favicon") =>
      companyId === null
        ? getApi().deleteBrandAsset(kind)
        : getApi().deleteCompanyBrandAsset(companyId, kind),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["tenant-theme", "editor-branding"] });
      void queryClient.invalidateQueries({ queryKey: ["branding"] });
      toast.success(t("theme.reset_done"));
    },
    onError: (error: unknown) => {
      toast.error(error instanceof ApiError ? error.message : t("theme.reset_failed"));
    },
  });
  const [draft, setDraft] = useState<ThemeOverride | null>(null);
  const [serverIssues, setServerIssues] = useState<ThemeIssue[]>([]);
  const [importError, setImportError] = useState<string | null>(null);

  useEffect(() => {
    const theme = themeQuery.data?.data;
    if (theme === undefined) return;
    if (companyId !== null && theme.company_layer == null) {
      // No company layer yet: seed the identity-free layer so the
      // tenant brand (and an empty save clearing the row) applies.
      setDraft({ extends: "justerp" } as ThemeOverride);
      return;
    }
    const stored = (theme.company_layer ?? theme.override) as Record<string, unknown> | null;
    setDraft(draftFromServer(stored));
  }, [themeQuery.data, companyId]);

  const live = useMemo(() => {
    if (draft === null) return null;
    // Company scope previews the layer merged over the tenant theme —
    // the same effective theme the server validates on save.
    const effective = companyId === null ? draft : (mergeThemeLayers(tenantLayer, draft) ?? draft);
    try {
      const resolved = resolveTheme(BASE_THEME, effective);
      const failures = checkContrast(resolved, BASE_THEME.contrast);
      const css = themeToCss(resolved);
      return { resolved, failures, css, grammar: [] as ThemeIssue[] };
    } catch (error) {
      if (error instanceof ThemeError) {
        return {
          resolved: null,
          failures: [] as ContrastFailure[],
          css: null,
          grammar: error.issues,
        };
      }
      throw error;
    }
  }, [draft, companyId, tenantLayer]);

  // Draft CSS wins over the applied tenant theme while the editor is open.
  useEffect(() => {
    const css = live?.css ?? null;
    let element = document.getElementById(PREVIEW_STYLE_ID);
    if (css === null) {
      element?.remove();
      return;
    }
    if (element === null) {
      element = document.createElement("style");
      element.id = PREVIEW_STYLE_ID;
      document.head.appendChild(element);
    }
    element.textContent = css;
    return () => {
      document.getElementById(PREVIEW_STYLE_ID)?.remove();
    };
  }, [live?.css]);

  const saveMutation = useMutation({
    // Spread: the request body must be a plain JSON record, and the draft
    // carries only JSON values (it round-trips through the API as such).
    mutationFn: (override: ThemeOverride) =>
      companyId === null
        ? getApi().putTheme({ ...override })
        : getApi().putCompanyTheme(companyId, { ...override }),
    onSuccess: (theme) => {
      setServerIssues([]);
      const brand = brandForTheme(theme);
      applyTenantTheme(theme.css, brand);
      if (tenantId !== null)
        writeCachedTheme(tenantId, { css: theme.css, etag: theme.etag, brand }, companyId);
      queryClient.setQueryData(["tenant-theme", "editor", scopeKey], {
        data: theme,
        etag: theme.etag,
        notModified: false,
      });
      toast.success(t("theme.saved"));
    },
    onError: (error: unknown) => {
      if (error instanceof ApiError && error.fieldErrors.length > 0) {
        setServerIssues(
          error.fieldErrors.map((item) => ({ path: item.field, message: item.message })),
        );
      } else {
        setServerIssues([{ path: "theme", message: t("theme.save_failed") }]);
      }
    },
  });

  const resetMutation = useMutation({
    mutationFn: () =>
      companyId === null ? getApi().deleteTheme() : getApi().deleteCompanyTheme(companyId),
    onSuccess: () => {
      setServerIssues([]);
      setDraft(emptyDraft());
      void queryClient.invalidateQueries({ queryKey: ["tenant-theme", "editor", scopeKey] });
      toast.success(t("theme.reset_done"));
    },
    onError: () => {
      toast.error(t("theme.reset_failed"));
    },
  });

  if (!isAdmin) {
    return (
      <div className="p-6">
        <h1 className="text-xl font-semibold">{t("theme.title")}</h1>
        <p
          role="alert"
          aria-label={t("theme.unavailable_label")}
          className="mt-2 text-sm text-muted-foreground"
        >
          {t("theme.unavailable")}
        </p>
      </div>
    );
  }

  if (themeQuery.isPending || draft === null || live === null) {
    return (
      <div className="p-6">
        <h1 className="text-xl font-semibold">{t("theme.title")}</h1>
        <p role="status" className="mt-2 text-sm text-muted-foreground">
          {t("theme.loading")}
        </p>
      </div>
    );
  }
  if (themeQuery.isError) {
    return (
      <div className="p-6">
        <h1 className="text-xl font-semibold">{t("theme.title")}</h1>
        <p role="alert" className="mt-2 text-sm text-destructive">
          {t("theme.load_failed")}{" "}
          <Button variant="outline" size="sm" onClick={() => void themeQuery.refetch()}>
            {t("access.common.retry")}
          </Button>
        </p>
      </div>
    );
  }

  const blocking = live.grammar.length > 0 || live.failures.length > 0;

  // Suggestions can repair tokens outside the curated rows (e.g. `ring`,
  // which aliases `primary`), so any color token is settable here.
  function setColorValue(token: string, mode: Mode, value: string): void {
    setDraft((current) => {
      if (current === null) return current;
      const colors = { ...(current.colors ?? {}) };
      const per = { ...perModeOf(colors[token]) };
      if (value === "") delete per[mode];
      else per[mode] = value;
      if (per.light === undefined && per.dark === undefined) delete colors[token];
      else colors[token] = per;
      return { ...current, colors };
    });
  }

  // Elevation tokens reset through the Default preset (applyShadowPreset
  // with null values), so only colors and radii need per-token reset here.
  function resetToken(group: "colors" | "radius", token: string): void {
    setDraft((current) => {
      if (current === null) return current;
      if (group === "colors") {
        const colors = { ...(current.colors ?? {}) };
        delete colors[token];
        return { ...current, colors };
      }
      const radius = { ...(current.radius ?? {}) };
      delete radius[token];
      return { ...current, radius };
    });
  }

  // Narrowed once: every closure below runs after the loading guard, so the
  // draft and live validation are non-null wherever they are used.
  const readyDraft: ThemeOverride = draft;
  const readyLive = live;
  const readyResolved = readyLive.resolved;

  function applySuggestion(failure: ContrastFailure, resolved: ResolvedTheme): void {
    setColorValue(failure.text, failure.mode, suggestFix(failure, resolved));
  }

  // FileReader (not Blob.text): jsdom's File lacks .text(), and FileReader
  // is the path every browser — and the test DOM — supports.
  function onImportFile(event: ChangeEvent<HTMLInputElement>): void {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (file === undefined) return;
    const reader = new FileReader();
    reader.onerror = () => {
      setImportError(t("theme.import_read_failed"));
    };
    reader.onload = () => {
      const text = reader.result;
      if (typeof text !== "string") {
        setImportError(t("theme.import_read_failed"));
        return;
      }
      let parsed: unknown;
      try {
        parsed = JSON.parse(text);
      } catch {
        setImportError(t("theme.import_invalid"));
        return;
      }
      if (typeof parsed !== "object" || parsed === null) {
        setImportError(t("theme.import_not_theme"));
        return;
      }
      // Spread over the empty draft: unknown keys survive the round trip
      // and the live validator flags whatever the engine rejects.
      const record = parsed as Record<string, unknown>;
      setDraft({ ...emptyDraft(), ...record });
      setImportError(null);
    };
    reader.readAsText(file);
  }

  function onSave(): void {
    setServerIssues([]);
    saveMutation.mutate(readyDraft);
  }

  function onScopeChange(next: string): void {
    setCompanyId(next === "" ? null : next);
    setDraft(null);
    setServerIssues([]);
    setImportError(null);
  }

  const previewBrand = readyDraft.id !== "" ? readyDraft.id : "preview";
  const scopeCompanyName =
    companyId === null
      ? null
      : (companies.find((company) => company.id === companyId)?.name ?? null);

  return (
    <div className="flex flex-col gap-6 p-4 md:p-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold">{t("theme.title")}</h1>
          <p className="mt-1 max-w-prose text-sm text-muted-foreground">
            Brand this tenant: colors, corner radius and elevation. The preview shows the draft in
            both modes; saving applies it to every user of this tenant without a deploy.
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <input
            ref={fileRef}
            type="file"
            accept="application/json,.json"
            className="sr-only"
            aria-label={t("theme.import_label")}
            onChange={onImportFile}
          />
          <Button variant="outline" size="sm" onClick={() => fileRef.current?.click()}>
            <Upload className="size-4" aria-hidden="true" />
            {t("theme.import_btn")}
          </Button>
          <Button variant="outline" size="sm" onClick={() => exportJson(readyDraft)}>
            <Download className="size-4" aria-hidden="true" />
            {t("theme.export_btn")}
          </Button>
          <Button
            variant="outline"
            size="sm"
            disabled={resetMutation.isPending}
            onClick={() => {
              setServerIssues([]);
              resetMutation.mutate();
            }}
          >
            <RotateCcw className="size-4" aria-hidden="true" />
            {t("theme.reset_btn")}
          </Button>
          <Button size="sm" disabled={blocking || saveMutation.isPending} onClick={onSave}>
            <Save className="size-4" aria-hidden="true" />
            {saveMutation.isPending ? t("access.common.saving") : t("theme.save")}
          </Button>
        </div>
      </div>

      {importError !== null && (
        <p role="alert" className="text-sm text-destructive">
          {importError}
        </p>
      )}

      {companies.length > 0 && (
        <div className="flex flex-wrap items-center gap-2">
          <Label htmlFor="theme-scope">{t("theme.scope_label")}</Label>
          <select
            id="theme-scope"
            className="h-11 min-w-44 rounded-md border border-input bg-background px-3 text-sm"
            value={companyId ?? ""}
            onChange={(event) => onScopeChange(event.target.value)}
          >
            <option value="">{t("theme.scope_tenant")}</option>
            {companies.map((company) => (
              <option key={company.id} value={company.id}>
                {company.name}
              </option>
            ))}
          </select>
          {scopeCompanyName !== null && (
            <p className="w-full text-sm text-muted-foreground">
              {t("theme.scope_company_hint", { name: scopeCompanyName })}
            </p>
          )}
        </div>
      )}

      <div className="grid gap-6 xl:grid-cols-[minmax(0,5fr)_minmax(0,7fr)]">
        <div className="flex flex-col gap-6">
          <section aria-labelledby="theme-identity" className="flex flex-col gap-3">
            <h2 id="theme-identity" className="text-sm font-semibold">
              Identity
            </h2>
            <div className="grid gap-3 sm:grid-cols-2">
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="theme-id">{t("theme.id_label")}</Label>
                <Input
                  id="theme-id"
                  value={readyDraft.id}
                  onChange={(event) => setDraft({ ...readyDraft, id: event.target.value })}
                />
              </div>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="theme-name">{t("theme.name_label")}</Label>
                <Input
                  id="theme-name"
                  value={readyDraft.name}
                  onChange={(event) => setDraft({ ...readyDraft, name: event.target.value })}
                />
              </div>
            </div>
          </section>

          <section aria-labelledby="theme-assets" className="flex flex-col gap-3">
            <h2 id="theme-assets" className="text-sm font-semibold">
              {t("theme.assets_title")}
            </h2>
            {(
              [
                { kind: "logo", asset: effectiveLogo },
                { kind: "favicon", asset: effectiveFavicon },
              ] as const
            ).map(({ kind, asset }) => {
              const inputId = `theme-${kind}-file`;
              const inherited =
                companyBranding !== null &&
                asset !== null &&
                companyBranding.company[kind] === null;
              return (
                <div key={kind} className="flex flex-wrap items-center gap-3 rounded-lg border p-3">
                  {asset?.url != null ? (
                    <img
                      src={asset.url}
                      alt=""
                      aria-hidden="true"
                      className="size-10 shrink-0 rounded-md border border-input object-contain"
                    />
                  ) : (
                    <span
                      aria-hidden="true"
                      className="flex size-10 shrink-0 items-center justify-center rounded-md border border-dashed border-input text-xs text-muted-foreground"
                    >
                      —
                    </span>
                  )}
                  <div className="flex min-w-0 flex-1 flex-col gap-1">
                    <span className="text-sm font-medium">
                      {kind === "logo" ? t("theme.logo_label") : t("theme.favicon_label")}
                    </span>
                    {inherited && (
                      <span className="text-xs text-muted-foreground">
                        {t("theme.asset_inherited")}
                      </span>
                    )}
                  </div>
                  <Input
                    id={inputId}
                    type="file"
                    accept=".png,.jpg,.jpeg,.webp,.svg"
                    className="sr-only"
                    aria-label={t("theme.asset_upload", { kind })}
                    disabled={assetMutation.isPending}
                    onChange={(event) => {
                      const file = event.target.files?.[0];
                      event.target.value = "";
                      if (file !== undefined) assetMutation.mutate({ kind, file });
                    }}
                  />
                  <Button
                    variant="outline"
                    size="sm"
                    disabled={assetMutation.isPending}
                    onClick={() => document.getElementById(inputId)?.click()}
                  >
                    <Upload className="size-4" aria-hidden="true" />
                    {t("theme.asset_upload", { kind })}
                  </Button>
                  <Button
                    variant="ghost"
                    size="sm"
                    disabled={asset === null || assetRemoval.isPending}
                    onClick={() => assetRemoval.mutate(kind)}
                    aria-label={t("theme.reset_token", { token: kind })}
                  >
                    <RotateCcw className="size-4" aria-hidden="true" />
                    {t("theme.asset_remove")}
                  </Button>
                </div>
              );
            })}
          </section>

          <section aria-labelledby="theme-colors" className="flex flex-col gap-4">
            <h2 id="theme-colors" className="text-sm font-semibold">
              Brand colors
            </h2>
            {COLOR_TOKENS.map((token) => {
              const per = perModeOf(readyDraft.colors?.[token]);
              const customized = per.light !== undefined || per.dark !== undefined;
              return (
                <div
                  key={token}
                  role="group"
                  aria-label={`${token} color`}
                  className="flex flex-col gap-2 rounded-lg border p-3"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-sm font-medium">{token}</span>
                    <Button
                      variant="ghost"
                      size="sm"
                      disabled={!customized}
                      onClick={() => resetToken("colors", token)}
                      aria-label={t("theme.reset_token", { token })}
                    >
                      <RotateCcw className="size-4" aria-hidden="true" />
                      {t("theme.reset_one")}
                    </Button>
                  </div>
                  {MODES.map((mode) => {
                    const raw = per[mode] ?? "";
                    const effective = live.resolved?.colors[mode]?.[token] ?? "";
                    return (
                      <div key={mode} className="flex flex-wrap items-center gap-2">
                        <label
                          htmlFor={`theme-${token}-${mode}`}
                          className="w-12 shrink-0 text-xs capitalize text-muted-foreground"
                        >
                          {mode}
                        </label>
                        <input
                          id={`theme-${token}-${mode}`}
                          type="color"
                          className="size-9 shrink-0 cursor-pointer rounded-md border border-input bg-background"
                          value={toColorInput(effective === "" ? raw : effective)}
                          onChange={(event) => setColorValue(token, mode, event.target.value)}
                        />
                        <Input
                          className="min-w-0 flex-1 font-mono text-xs"
                          value={raw}
                          placeholder={effective === "" ? undefined : effective}
                          aria-label={`${token} ${mode} value (hex or {alias})`}
                          onChange={(event) => setColorValue(token, mode, event.target.value)}
                        />
                      </div>
                    );
                  })}
                </div>
              );
            })}
          </section>

          <section aria-labelledby="theme-radius" className="flex flex-col gap-2">
            <h2 id="theme-radius" className="text-sm font-semibold">
              Corner radius
            </h2>
            <div className="flex flex-wrap gap-2" role="group" aria-label={t("theme.radius_label")}>
              {RADIUS_PRESETS.map((preset) => (
                <Button
                  key={preset.label}
                  variant="outline"
                  size="sm"
                  onClick={() =>
                    setDraft((current) => {
                      if (current === null) return current;
                      const radius = { ...(current.radius ?? {}) };
                      for (const key of Object.keys(BASE_THEME.radius)) delete radius[key];
                      if (preset.values !== null) Object.assign(radius, preset.values);
                      return { ...current, radius };
                    })
                  }
                >
                  {preset.label}
                </Button>
              ))}
              <Button
                variant="ghost"
                size="sm"
                onClick={() =>
                  setDraft((current) => {
                    if (current === null) return current;
                    const radius = { ...(current.radius ?? {}) };
                    for (const key of Object.keys(BASE_THEME.radius)) delete radius[key];
                    return { ...current, radius };
                  })
                }
                aria-label={t("theme.radius_reset")}
              >
                <RotateCcw className="size-4" aria-hidden="true" />
                {t("theme.reset_one")}
              </Button>
            </div>
            <p className="text-xs text-muted-foreground">
              Current middle radius: {readyResolved?.scalars["radius-md"] ?? "…"}
            </p>
          </section>

          <section aria-labelledby="theme-elevation" className="flex flex-col gap-2">
            <h2 id="theme-elevation" className="text-sm font-semibold">
              Shadows
            </h2>
            <div
              className="flex flex-wrap gap-2"
              role="group"
              aria-label={t("theme.elevation_label")}
            >
              {SHADOW_PRESETS.map((preset) => (
                <Button
                  key={preset.label}
                  variant="outline"
                  size="sm"
                  onClick={() =>
                    setDraft((current) => {
                      if (current === null) return current;
                      return applyShadowPreset(current, preset.values, baseShadowKeys(BASE_THEME));
                    })
                  }
                >
                  {preset.label}
                </Button>
              ))}
            </div>
          </section>

          <section aria-labelledby="theme-contrast" className="flex flex-col gap-2">
            <h2 id="theme-contrast" className="text-sm font-semibold">
              Contrast checks
            </h2>
            <div aria-live="polite" className="flex flex-col gap-2">
              {readyLive.grammar.length === 0 && readyLive.failures.length === 0 && (
                <p className="text-sm text-muted-foreground">
                  Every grammar and contrast rule passes in both modes.
                </p>
              )}
              {readyLive.grammar.map((issue) => (
                <p key={issue.path} role="alert" className="text-sm text-destructive">
                  {issue.path}: {issue.message}
                </p>
              ))}
              {readyLive.failures.map((failure) => (
                <div
                  key={`${failure.mode}-${failure.text}-${failure.on}`}
                  className="flex flex-wrap items-center gap-2 rounded-lg border border-destructive/50 p-2 text-sm"
                >
                  <TriangleAlert className="size-4 shrink-0 text-destructive" aria-hidden="true" />
                  <span className="min-w-0 flex-1">{failureLabel(failure, t)}</span>
                  {readyResolved !== null && (
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() => applySuggestion(failure, readyResolved)}
                    >
                      Use {suggestFix(failure, readyResolved)}
                    </Button>
                  )}
                </div>
              ))}
            </div>
          </section>

          {serverIssues.length > 0 && (
            <section aria-labelledby="theme-server" className="flex flex-col gap-2">
              <h2 id="theme-server" className="text-sm font-semibold">
                Server validation
              </h2>
              {serverIssues.map((issue) => (
                <p key={issue.path} role="alert" className="text-sm text-destructive">
                  {issue.path}: {issue.message}
                </p>
              ))}
            </section>
          )}
        </div>

        <div className="flex min-w-0 flex-col gap-2">
          <h2 className="text-sm font-semibold">{t("theme.live_preview")}</h2>
          <ThemePreview brand={previewBrand} />
        </div>
      </div>
    </div>
  );
}
