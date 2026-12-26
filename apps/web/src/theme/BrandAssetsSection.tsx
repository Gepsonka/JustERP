import { useI18n } from "@justerp/engine";
import { Button, Input } from "@justerp/ui";
import { RotateCcw, Upload } from "lucide-react";
import { useRef, type JSX } from "react";
import type { useBrandAssets } from "./useBrandAssets.js";

type BrandAssets = ReturnType<typeof useBrandAssets>;

/**
 * Logo and favicon rows for the theme editor (issue 109, §20).
 *
 * Each row shows the effective file (token-authenticated blob preview,
 * never a bearer-only `/api/` URL in an `<img src>`), an upload button
 * and a remove button. The file input is focus-skipped (`tabIndex={-1}`,
 * opened through a ref): one tab stop per row, and the remove button
 * names the kind it removes, matching its accessible name.
 */
export function BrandAssetsSection({ branding }: { branding: BrandAssets }): JSX.Element {
  const { t } = useI18n();
  const logoInputRef = useRef<HTMLInputElement | null>(null);
  const faviconInputRef = useRef<HTMLInputElement | null>(null);
  const rows = [
    { kind: "logo", view: branding.logo, inputRef: logoInputRef },
    { kind: "favicon", view: branding.favicon, inputRef: faviconInputRef },
  ] as const;

  return (
    <section aria-labelledby="theme-assets" className="flex flex-col gap-3">
      <h2 id="theme-assets" className="text-sm font-semibold">
        {t("theme.assets_title")}
      </h2>
      {rows.map(({ kind, view, inputRef }) => (
        <div key={kind} className="flex flex-wrap items-center gap-3 rounded-lg border p-3">
          {view.previewUrl !== null ? (
            <img
              src={view.previewUrl}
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
            {view.inherited && (
              <span className="text-xs text-muted-foreground">{t("theme.asset_inherited")}</span>
            )}
          </div>
          <Input
            ref={inputRef}
            id={`theme-${kind}-file`}
            type="file"
            accept=".png,.jpg,.jpeg,.webp,.ico"
            className="sr-only h-px w-px max-md:min-h-0"
            tabIndex={-1}
            aria-hidden="true"
            disabled={branding.isBusy}
            onChange={(event) => {
              const file = event.target.files?.[0];
              event.target.value = "";
              if (file !== undefined) branding.upload(kind, file);
            }}
          />
          <Button
            variant="outline"
            size="sm"
            disabled={branding.isBusy}
            onClick={() => inputRef.current?.click()}
            aria-label={t("theme.asset_upload", { kind })}
          >
            <Upload className="size-4" aria-hidden="true" />
            {t("theme.asset_upload", { kind })}
          </Button>
          <Button
            variant="ghost"
            size="sm"
            disabled={view.asset === null || branding.isBusy}
            onClick={() => branding.remove(kind)}
            aria-label={t("theme.asset_remove", { kind })}
          >
            <RotateCcw className="size-4" aria-hidden="true" />
            {t("theme.asset_remove", { kind })}
          </Button>
        </div>
      ))}
    </section>
  );
}
