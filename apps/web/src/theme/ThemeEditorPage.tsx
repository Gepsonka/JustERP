import { ApiError, useI18n, useIsTenantAdmin, useSessionStore } from "@justerp/engine";
import {
  Badge,
  Button,
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
  ConfirmDialog,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
  Input,
  Label,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
  ThemeError,
  checkContrast,
  mergeThemeLayers,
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
import baseThemeJson from "@justerp/ui/themes/justerp.theme.json";
import { useMutation, useQuery, useQueryClient, keepPreviousData } from "@tanstack/react-query";
import { Download, Info, RotateCcw, Save, TriangleAlert, Upload } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type ChangeEvent, type JSX } from "react";
import { getApi } from "../app/api.js";
import { BrandAssetsSection } from "./BrandAssetsSection.js";
import { themeKeys } from "./queryKeys.js";
import { applyTenantTheme, brandForTheme, writeCachedTheme } from "./tenantTheme.js";
import { ThemeColorField } from "./ThemeColorField.js";
import {
  draftFingerprint,
  draftFromServer,
  emptyDraft,
  emptyLayerDraft,
  perModeOf,
  suggestFix,
} from "./themeDraft.js";
import { ThemeElevationSection, ThemeRadiusSection } from "./ThemePresetSections.js";
import { useBrandAssets } from "./useBrandAssets.js";
import { useThemeScope } from "./useThemeScope.js";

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
 * contrast warnings with one-click fixes, per-token reset, and
 * import/export. Save stays disabled while any grammar or contrast rule
 * fails — the server re-validates with the same rules before persisting.
 *
 * Scope (issue 109, §8): the tenant theme applies to every company; a
 * company layer overrides it for that company's users only. The preview
 * merges the draft over the tenant theme, and the server validates the
 * same merged result, so both agree on what the company will see. A
 * scope switch keeps the editor mounted (the previous document stays as
 * placeholder data while the new one loads) and returns focus to the
 * scope control.
 */
export function ThemeEditorPage(): JSX.Element {
  const { t } = useI18n();
  const isAdmin = useIsTenantAdmin();
  const tenantId = useSessionStore((state) => state.tenantId);
  const queryClient = useQueryClient();
  const importRef = useRef<HTMLInputElement>(null);
  const switchingRef = useRef(false);
  const [draft, setDraft] = useState<ThemeOverride | null>(null);
  const [serverIssues, setServerIssues] = useState<ThemeIssue[]>([]);
  const [importError, setImportError] = useState<string | null>(null);
  const [scopeSwitching, setScopeSwitching] = useState(false);
  const lastLoadedRef = useRef<string | null>(null);

  const isDirty =
    // eslint-disable-next-line react-hooks/refs -- pre-existing ref read during render; moving it into state changes re-render timing
    draft !== null && lastLoadedRef.current !== null
      ? // eslint-disable-next-line react-hooks/refs -- pre-existing ref read during render; moving it into state changes re-render timing
        draftFingerprint(draft) !== lastLoadedRef.current
      : false;

  const scope = useThemeScope(isAdmin, isDirty, () => {
    // Commit a scope change: the editor stays mounted (the theme query
    // keeps the previous draft as placeholder data) and the draft is
    // reseeded when the new scope's theme arrives.
    switchingRef.current = true;
    setScopeSwitching(true);
    setServerIssues([]);
    setImportError(null);
  });
  const { companyId, scopeKey } = scope;

  const themeQuery = useQuery({
    queryKey: themeKeys.editor(scopeKey),
    queryFn: () => (companyId === null ? getApi().getTheme() : getApi().getCompanyTheme(companyId)),
    // A scope switch must not unmount the editor (that threw keyboard
    // focus to <body>): keep the previous document as placeholder data
    // while the new scope loads, and mark the area busy until it lands.
    placeholderData: keepPreviousData,
    retry: false,
  });
  // Tenant layer the company preview merges over (tenant scope edits it
  // directly, so no second query there). Best-effort: a pending tenant
  // theme previews the draft alone until it arrives.
  const tenantThemeQuery = useQuery({
    queryKey: themeKeys.editorTenant,
    queryFn: () => getApi().getTheme(),
    enabled: isAdmin && companyId !== null,
    retry: false,
    staleTime: 30_000,
  });
  const tenantLayer = companyId === null ? null : (tenantThemeQuery.data?.data.override ?? null);
  const branding = useBrandAssets(companyId, scopeKey, isAdmin, tenantId, {
    onSaved: () => toast.success(t("theme.saved")),
    onReset: () => toast.success(t("theme.reset_done")),
    onFailed: (message) =>
      toast.error(
        message === "save_failed" || message === "reset_failed" ? t(`theme.${message}`) : message,
      ),
  });

  useEffect(() => {
    const theme = themeQuery.data?.data;
    if (theme === undefined) return;
    // Placeholder data belongs to the previous scope: never seed the
    // draft from it (it would overwrite the user's current draft before
    // the new scope's document arrives).
    if (themeQuery.isPlaceholderData) return;
    const stored =
      companyId !== null && theme.company_layer == null
        ? // No company layer yet: seed the identity-free layer so the
          // tenant brand (and an empty save clearing the row) applies.
          emptyLayerDraft()
        : draftFromServer(theme.company_layer ?? theme.override ?? null);
    lastLoadedRef.current = draftFingerprint(stored);
    // eslint-disable-next-line react-hooks/set-state-in-effect -- pre-existing state sync from loaded data; deriving it during render changes when the draft resets
    setDraft(stored);
    setScopeSwitching(false);
    if (switchingRef.current) {
      // A scope switch completed: the control never unmounted, so put
      // keyboard focus back on it (deferred past the inert release).
      switchingRef.current = false;
      window.setTimeout(() => scope.scopeSelectRef.current?.focus(), 0);
    }
  }, [themeQuery.data, themeQuery.isPlaceholderData, companyId, scope.scopeSelectRef]);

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
      queryClient.setQueryData(themeKeys.editor(scopeKey), {
        data: theme,
        etag: theme.etag,
        notModified: false,
      });
      lastLoadedRef.current = draftFingerprint(theme.company_layer ?? theme.override ?? null);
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
      void queryClient.invalidateQueries({ queryKey: themeKeys.editor(scopeKey) });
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

  // A hard first-load failure must reach the error branch: with no draft
  // there is nothing to render, and the loading branch would hide the
  // Retry forever.
  if (themeQuery.isError && draft === null) {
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
  if (draft === null || live === null) {
    return (
      <div className="p-6">
        <h1 className="text-xl font-semibold">{t("theme.title")}</h1>
        <p role="status" className="mt-2 text-sm text-muted-foreground">
          {t("theme.loading")}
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
      // eslint-disable-next-line @typescript-eslint/no-dynamic-delete -- removes a key from a local copy of a string-keyed record
      if (value === "") delete per[mode];
      else per[mode] = value;
      // eslint-disable-next-line @typescript-eslint/no-dynamic-delete -- removes a key from a local copy of a string-keyed record
      if (per.light === undefined && per.dark === undefined) delete colors[token];
      else colors[token] = per;
      return { ...current, colors };
    });
  }

  function resetColorToken(token: string): void {
    setDraft((current) => {
      if (current === null) return current;
      const colors = { ...(current.colors ?? {}) };
      // eslint-disable-next-line @typescript-eslint/no-dynamic-delete -- removes a key from a local copy of a string-keyed record
      delete colors[token];
      return { ...current, colors };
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
    // An imported draft would be discarded when the new scope's document
    // reseeds the draft, so imports wait for the switch to finish.
    if (scopeSwitching || file === undefined) return;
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
    // A scope switch keeps the previous draft mounted while the new
    // document loads; saving then would write that draft into the new
    // scope. The toolbar is disabled meanwhile — this guard covers
    // programmatic calls too.
    if (scopeSwitching) return;
    setServerIssues([]);
    saveMutation.mutate(readyDraft);
  }

  const previewBrand = readyDraft.id !== "" ? readyDraft.id : "preview";

  return (
    <div className="flex flex-col gap-6 p-4 md:p-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold">{t("theme.title")}</h1>
          <p className="mt-1 max-w-prose text-sm text-muted-foreground">{t("theme.description")}</p>
        </div>
        <fieldset className="flex flex-wrap gap-2" disabled={scopeSwitching}>
          <input
            ref={importRef}
            id="theme-import-file"
            type="file"
            accept="application/json,.json"
            className="sr-only"
            tabIndex={-1}
            aria-hidden="true"
            onChange={onImportFile}
          />
          <Button
            variant="outline"
            size="sm"
            aria-label={t("theme.import_label")}
            onClick={() => importRef.current?.click()}
          >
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
            disabled={resetMutation.isPending || scopeSwitching}
            onClick={() => {
              if (scopeSwitching) return;
              setServerIssues([]);
              resetMutation.mutate();
            }}
          >
            <RotateCcw className="size-4" aria-hidden="true" />
            {t("theme.reset_btn")}
          </Button>
          <Button
            size="sm"
            disabled={blocking || saveMutation.isPending || scopeSwitching}
            onClick={onSave}
          >
            <Save className="size-4" aria-hidden="true" />
            {saveMutation.isPending ? t("access.common.saving") : t("theme.save")}
          </Button>
        </fieldset>
      </div>

      {importError !== null && (
        <p role="alert" className="text-sm text-destructive">
          {importError}
        </p>
      )}

      {scope.companies.length > 0 && (
        <div className="flex flex-wrap items-center gap-2">
          <Label htmlFor="theme-scope">{t("theme.scope_label")}</Label>
          <Select
            value={companyId ?? "tenant"}
            disabled={scopeSwitching}
            onValueChange={(value) => scope.requestScopeChange(value === "tenant" ? null : value)}
          >
            <SelectTrigger
              id="theme-scope"
              ref={scope.scopeSelectRef}
              className="min-h-[44px] min-w-44"
              aria-label={t("theme.scope_label")}
            >
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="tenant">{t("theme.scope_tenant")}</SelectItem>
              {/* eslint-disable-next-line react-hooks/refs -- pre-existing ref read during render; moving it into state changes re-render timing */}
              {scope.companies.map((company) => (
                <SelectItem key={company.id} value={company.id}>
                  {company.name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          {/* eslint-disable-next-line react-hooks/refs -- pre-existing ref read during render; moving it into state changes re-render timing */}
          {scope.selectedCompanyName !== null && (
            <p className="w-full text-sm text-muted-foreground">
              {/* eslint-disable-next-line react-hooks/refs -- pre-existing ref read during render; moving it into state changes re-render timing */}
              {t("theme.scope_company_hint", { name: scope.selectedCompanyName })}
            </p>
          )}
          {/* eslint-disable-next-line react-hooks/refs -- pre-existing ref read during render; moving it into state changes re-render timing */}
          {scope.companiesCapped && (
            <p className="w-full text-xs text-muted-foreground">{t("theme.scope_company_cap")}</p>
          )}
        </div>
      )}

      <div
        className="grid gap-6 xl:grid-cols-[minmax(0,5fr)_minmax(0,7fr)]"
        inert={scopeSwitching || undefined}
        aria-busy={scopeSwitching || undefined}
      >
        {scopeSwitching && (
          <p role="status" className="text-sm text-muted-foreground xl:col-span-2">
            {t("theme.loading")}
          </p>
        )}
        <div className="flex flex-col gap-6">
          <section aria-labelledby="theme-identity" className="flex flex-col gap-3">
            <h2 id="theme-identity" className="text-sm font-semibold">
              {t("theme.identity_title")}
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

          <BrandAssetsSection branding={branding} />

          <section aria-labelledby="theme-colors" className="flex flex-col gap-4">
            <h2 id="theme-colors" className="text-sm font-semibold">
              {t("theme.colors_title")}
            </h2>
            {COLOR_TOKENS.map((token) => {
              const per = perModeOf(readyDraft.colors?.[token]);
              const customized = per.light !== undefined || per.dark !== undefined;
              return (
                <ThemeColorField
                  key={token}
                  token={token}
                  raw={per}
                  effective={{
                    // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
                    light: live.resolved?.colors.light?.[token],
                    // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
                    dark: live.resolved?.colors.dark?.[token],
                  }}
                  customized={customized}
                  onSetColor={setColorValue}
                  onResetToken={resetColorToken}
                />
              );
            })}
          </section>

          <ThemeRadiusSection setDraft={setDraft} base={BASE_THEME} resolved={readyResolved} />
          <ThemeElevationSection setDraft={setDraft} base={BASE_THEME} />

          <section aria-labelledby="theme-contrast" className="flex flex-col gap-2">
            <h2 id="theme-contrast" className="text-sm font-semibold">
              {t("theme.contrast_title")}
            </h2>
            <div aria-live="polite" className="flex flex-col gap-2">
              {readyLive.grammar.length === 0 && readyLive.failures.length === 0 && (
                <p className="text-sm text-muted-foreground">{t("theme.contrast_passing")}</p>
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
                      {t("theme.apply_fix", { suggestion: suggestFix(failure, readyResolved) })}
                    </Button>
                  )}
                </div>
              ))}
            </div>
          </section>

          {serverIssues.length > 0 && (
            <section aria-labelledby="theme-server" className="flex flex-col gap-2">
              <h2 id="theme-server" className="text-sm font-semibold">
                {t("theme.server_title")}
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

      <ConfirmDialog
        // eslint-disable-next-line react-hooks/refs -- pre-existing ref read during render; moving it into state changes re-render timing
        open={scope.confirmOpen}
        onOpenChange={(open) => {
          if (!open) scope.closeConfirm();
        }}
        title={t("theme.scope_dirty_title")}
        description={t("theme.scope_dirty_body")}
        confirmLabel={t("theme.scope_dirty_confirm")}
        cancelLabel={t("access.common.cancel")}
        onConfirm={() => scope.confirmScopeChange()}
      />
    </div>
  );
}
