import { useEffect, useMemo, useRef, useState } from "react";
import type { ChangeEvent, JSX } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError, useIsTenantAdmin, useSessionStore } from "@justerp/engine";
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
  bestForeground,
  checkContrast,
  resolveTheme,
  themeToCss,
  toast,
  type ContrastFailure,
  type Mode,
  type PerMode,
  type ResolvedTheme,
  type ThemeConfig,
  type ThemeIssue,
  type ThemeOverride,
} from "@justerp/ui";
import { Download, Info, RotateCcw, Save, TriangleAlert, Upload } from "lucide-react";
import baseThemeJson from "@justerp/ui/themes/justerp.theme.json";
import { getApi } from "../app/api.js";
import { applyTenantTheme, brandForTheme, writeCachedTheme } from "./tenantTheme.js";

const BASE_THEME = baseThemeJson as ThemeConfig;

/** Style element carrying the draft CSS; after the tenant style, so it wins. */
const PREVIEW_STYLE_ID = "justerp-theme-preview";

/** Brand color tokens the editor exposes (issue #109 §17.6). */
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

/** Shadow presets: None / Soft / Default (= base) / Strong. */
const SHADOW_PRESETS: {
  label: string;
  values: Record<string, PerMode> | null;
}[] = [
  {
    label: "None",
    values: {
      "shadow-xs": "none",
      "shadow-sm": "none",
      "shadow-md": "none",
      "shadow-lg": "none",
    },
  },
  {
    label: "Soft",
    values: {
      "shadow-xs": { light: "0 1px 1px #00000008", dark: "0 1px 1px #00000033" },
      "shadow-sm": { light: "0 1px 2px #0000000a", dark: "0 1px 3px #0000004d" },
      "shadow-md": { light: "0 2px 4px -2px #0000000d", dark: "0 3px 6px -2px #00000059" },
      "shadow-lg": { light: "0 6px 12px -4px #00000012", dark: "0 8px 16px -4px #00000066" },
    },
  },
  { label: "Default", values: null },
  {
    label: "Strong",
    values: {
      "shadow-xs": { light: "0 1px 2px #00000014", dark: "0 1px 2px #00000099" },
      "shadow-sm": { light: "0 2px 4px #00000024", dark: "0 2px 4px #000000b3" },
      "shadow-md": { light: "0 8px 16px -2px #00000029", dark: "0 8px 16px -2px #000000cc" },
      "shadow-lg": { light: "0 20px 40px -4px #00000033", dark: "0 20px 40px -4px #000000e6" },
    },
  },
];

function emptyDraft(): ThemeOverride {
  return { id: "custom", name: "Custom theme", extends: "justerp" };
}

/** Seed the draft from the stored override; unknown shapes fall back to empty. */
function draftFromServer(override: Record<string, unknown> | null): ThemeOverride {
  if (override === null || typeof override !== "object") return emptyDraft();
  return { ...emptyDraft(), ...override } as ThemeOverride;
}

function perModeOf(value: PerMode | undefined): { light?: string; dark?: string } {
  if (typeof value === "string") return { light: value, dark: value };
  return value ?? {};
}

/** Expand `#rgb` for the native color input, which needs `#rrggbb`. */
function toColorInput(hex: string): string {
  if (/^#[0-9a-fA-F]{3}$/.test(hex)) {
    const [, r, g, b] = hex;
    return `#${r}${r}${g}${g}${b}${b}`;
  }
  return /^#[0-9a-fA-F]{6}$/.test(hex) ? hex : "#000000";
}

function failureLabel(failure: ContrastFailure): string {
  const ratio = Math.round(failure.ratio * 100) / 100;
  return `${failure.mode}: ${failure.text} on ${failure.on} — ${ratio}:1 (needs ${failure.min}:1)`;
}

/** Best readable candidate for a failing pair (always meets the minimum). */
function suggestFix(failure: ContrastFailure, resolved: ResolvedTheme): string {
  const ground = resolved.colors[failure.mode]?.[failure.on] ?? "#ffffff";
  const current = resolved.colors[failure.mode]?.[failure.text] ?? "#000000";
  return bestForeground(ground, [current, "#ffffff", "#000000"]);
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

/** Live preview of real components under the draft theme, in both modes. */
function ThemePreview({ brand }: { brand: string }): JSX.Element {
  return (
    <div className="grid gap-4 lg:grid-cols-2">
      {MODES.map((mode) => (
        <section
          key={mode}
          aria-label={`${mode} mode preview`}
          data-theme={mode}
          data-brand={brand}
          className="rounded-lg border border-border bg-background p-4 text-foreground"
        >
          <h3 className="mb-3 text-sm font-semibold capitalize">{mode} mode</h3>
          <div className="flex flex-col gap-4">
            <div className="flex flex-wrap gap-2">
              <Button size="sm">Primary</Button>
              <Button size="sm" variant="secondary">
                Secondary
              </Button>
              <Button size="sm" variant="outline">
                Outline
              </Button>
              <Button size="sm" variant="destructive">
                Delete
              </Button>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <Badge>Default</Badge>
              <Badge variant="secondary">Secondary</Badge>
              <Badge variant="destructive">Blocked</Badge>
              <Badge variant="outline">Draft</Badge>
            </div>
            <div className="flex flex-col gap-2">
              <Label htmlFor={`preview-search-${mode}`}>Search records</Label>
              <Input id={`preview-search-${mode}`} placeholder="Type to filter…" />
            </div>
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Record</TableHead>
                  <TableHead>Status</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                <TableRow>
                  <TableCell>CUST-00001</TableCell>
                  <TableCell>Paid</TableCell>
                </TableRow>
                <TableRow>
                  <TableCell>CUST-00002</TableCell>
                  <TableCell>Pending</TableCell>
                </TableRow>
              </TableBody>
            </Table>
            <Card className="border-destructive">
              <CardHeader className="flex flex-row items-center gap-2 space-y-0 pb-2">
                <Info className="size-4 text-destructive" aria-hidden="true" />
                <CardTitle className="text-sm">Overdue invoices need review</CardTitle>
              </CardHeader>
              <CardContent>
                <CardDescription>Two records are past their due date.</CardDescription>
              </CardContent>
            </Card>
            <div>
              <Dialog>
                <DialogTrigger asChild>
                  <Button size="sm" variant="outline">
                    Open dialog
                  </Button>
                </DialogTrigger>
                <DialogContent>
                  <DialogHeader>
                    <DialogTitle>Confirm change</DialogTitle>
                    <DialogDescription>
                      Dialogs open with the applied theme, not the draft.
                    </DialogDescription>
                  </DialogHeader>
                </DialogContent>
              </Dialog>
            </div>
            <p className="text-sm text-muted-foreground">
              Body copy in <span className="text-foreground">foreground</span> on{" "}
              <span className="bg-muted px-1">muted</span>
            </p>
          </div>
        </section>
      ))}
    </div>
  );
}

/**
 * Tenant theme editor (issue #109 §17.6): brand color pickers, radius
 * and shadow presets, live preview in both modes, contrast warnings
 * with one-click fixes, per-token reset, import/export. Save stays
 * disabled while any grammar or contrast rule fails — the server
 * re-validates with the same rules before persisting.
 */
export function ThemeEditorPage(): JSX.Element {
  const isAdmin = useIsTenantAdmin();
  const tenantId = useSessionStore((state) => state.tenantId);
  const queryClient = useQueryClient();
  const fileRef = useRef<HTMLInputElement>(null);
  const themeQuery = useQuery({
    queryKey: ["tenant-theme", "editor"],
    queryFn: () => getApi().getTheme(),
    retry: false,
  });
  const [draft, setDraft] = useState<ThemeOverride | null>(null);
  const [serverIssues, setServerIssues] = useState<ThemeIssue[]>([]);
  const [importError, setImportError] = useState<string | null>(null);

  useEffect(() => {
    const override = themeQuery.data?.data.override;
    if (override !== undefined) setDraft(draftFromServer(override));
  }, [themeQuery.data]);

  const live = useMemo(() => {
    if (draft === null) return null;
    try {
      const resolved = resolveTheme(BASE_THEME, draft);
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
  }, [draft]);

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
    mutationFn: (override: ThemeOverride) => getApi().putTheme({ ...override }),
    onSuccess: (theme) => {
      setServerIssues([]);
      const brand = brandForTheme(theme);
      applyTenantTheme(theme.css, brand);
      if (tenantId !== null)
        writeCachedTheme(tenantId, { css: theme.css, etag: theme.etag, brand });
      queryClient.setQueryData(["tenant-theme", "editor"], {
        data: theme,
        etag: theme.etag,
        notModified: false,
      });
      toast.success("Theme saved — every user of this tenant gets it on reload.");
    },
    onError: (error: unknown) => {
      if (error instanceof ApiError && error.fieldErrors.length > 0) {
        setServerIssues(
          error.fieldErrors.map((item) => ({ path: item.field, message: item.message })),
        );
      } else {
        setServerIssues([{ path: "theme", message: "Could not save the theme." }]);
      }
    },
  });

  const resetMutation = useMutation({
    mutationFn: () => getApi().deleteTheme(),
    onSuccess: () => {
      setServerIssues([]);
      setDraft(emptyDraft());
      void queryClient.invalidateQueries({ queryKey: ["tenant-theme", "editor"] });
      toast.success("Theme reset to the built-in default.");
    },
    onError: () => {
      toast.error("Could not reset the theme.");
    },
  });

  if (!isAdmin) {
    return (
      <div className="p-6">
        <h1 className="text-xl font-semibold">Theme</h1>
        <p
          role="alert"
          aria-label="Theme editor unavailable"
          className="mt-2 text-sm text-muted-foreground"
        >
          Theme editing is limited to Tenant Admins.
        </p>
      </div>
    );
  }

  if (themeQuery.isPending || draft === null || live === null) {
    return (
      <div className="p-6">
        <h1 className="text-xl font-semibold">Theme</h1>
        <p role="status" className="mt-2 text-sm text-muted-foreground">
          Loading the tenant theme…
        </p>
      </div>
    );
  }
  if (themeQuery.isError) {
    return (
      <div className="p-6">
        <h1 className="text-xl font-semibold">Theme</h1>
        <p role="alert" className="mt-2 text-sm text-destructive">
          Could not load the tenant theme.{" "}
          <Button variant="outline" size="sm" onClick={() => void themeQuery.refetch()}>
            Retry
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

  function resetToken(group: "colors" | "radius" | "shadow", token: string): void {
    setDraft((current) => {
      if (current === null) return current;
      if (group === "colors") {
        const colors = { ...(current.colors ?? {}) };
        delete colors[token];
        return { ...current, colors };
      }
      if (group === "radius") {
        const radius = { ...(current.radius ?? {}) };
        delete radius[token];
        return { ...current, radius };
      }
      const shadow = { ...(current.shadow ?? {}) };
      delete shadow[token];
      return { ...current, shadow };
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
      setImportError("Could not read that file.");
    };
    reader.onload = () => {
      const text = reader.result;
      if (typeof text !== "string") {
        setImportError("Could not read that file.");
        return;
      }
      let parsed: unknown;
      try {
        parsed = JSON.parse(text);
      } catch {
        setImportError("That file is not valid JSON.");
        return;
      }
      if (typeof parsed !== "object" || parsed === null) {
        setImportError("That file is not a theme export (expected a JSON object).");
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

  const previewBrand = readyDraft.id !== "" ? readyDraft.id : "preview";

  return (
    <div className="flex flex-col gap-6 p-4 md:p-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold">Theme</h1>
          <p className="mt-1 max-w-prose text-sm text-muted-foreground">
            Brand this tenant: colors, corner radius and shadows. The preview shows the draft in
            both modes; saving applies it to every user of this tenant without a deploy.
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <input
            ref={fileRef}
            type="file"
            accept="application/json,.json"
            className="sr-only"
            aria-label="Import theme JSON"
            onChange={onImportFile}
          />
          <Button variant="outline" size="sm" onClick={() => fileRef.current?.click()}>
            <Upload className="size-4" aria-hidden="true" />
            Import
          </Button>
          <Button variant="outline" size="sm" onClick={() => exportJson(readyDraft)}>
            <Download className="size-4" aria-hidden="true" />
            Export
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
            Reset to default
          </Button>
          <Button size="sm" disabled={blocking || saveMutation.isPending} onClick={onSave}>
            <Save className="size-4" aria-hidden="true" />
            {saveMutation.isPending ? "Saving…" : "Save theme"}
          </Button>
        </div>
      </div>

      {importError !== null && (
        <p role="alert" className="text-sm text-destructive">
          {importError}
        </p>
      )}

      <div className="grid gap-6 xl:grid-cols-[minmax(0,5fr)_minmax(0,7fr)]">
        <div className="flex flex-col gap-6">
          <section aria-labelledby="theme-identity" className="flex flex-col gap-3">
            <h2 id="theme-identity" className="text-sm font-semibold">
              Identity
            </h2>
            <div className="grid gap-3 sm:grid-cols-2">
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="theme-id">Theme id</Label>
                <Input
                  id="theme-id"
                  value={readyDraft.id}
                  onChange={(event) => setDraft({ ...readyDraft, id: event.target.value })}
                />
              </div>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="theme-name">Theme name</Label>
                <Input
                  id="theme-name"
                  value={readyDraft.name}
                  onChange={(event) => setDraft({ ...readyDraft, name: event.target.value })}
                />
              </div>
            </div>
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
                      aria-label={`Reset ${token} to the default`}
                    >
                      <RotateCcw className="size-4" aria-hidden="true" />
                      Reset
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
                          className="size-9 shrink-0 cursor-pointer rounded border border-input bg-background"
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
            <div className="flex flex-wrap gap-2" role="group" aria-label="Radius presets">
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
                aria-label="Reset corner radius to the default"
              >
                <RotateCcw className="size-4" aria-hidden="true" />
                Reset
              </Button>
            </div>
            <p className="text-xs text-muted-foreground">
              Current middle radius: {readyResolved?.scalars["radius-md"] ?? "…"}
            </p>
          </section>

          <section aria-labelledby="theme-shadow" className="flex flex-col gap-2">
            <h2 id="theme-shadow" className="text-sm font-semibold">
              Shadows
            </h2>
            <div className="flex flex-wrap gap-2" role="group" aria-label="Shadow presets">
              {SHADOW_PRESETS.map((preset) => (
                <Button
                  key={preset.label}
                  variant="outline"
                  size="sm"
                  onClick={() =>
                    setDraft((current) => {
                      if (current === null) return current;
                      const shadow = { ...(current.shadow ?? {}) };
                      for (const key of Object.keys(BASE_THEME.shadow)) delete shadow[key];
                      if (preset.values !== null) Object.assign(shadow, preset.values);
                      return { ...current, shadow };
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
                  <span className="min-w-0 flex-1">{failureLabel(failure)}</span>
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
          <h2 className="text-sm font-semibold">Live preview</h2>
          <ThemePreview brand={previewBrand} />
        </div>
      </div>
    </div>
  );
}
