import { useI18n } from "@justerp/engine";
import { Button, type ResolvedTheme, type ThemeConfig, type ThemeOverride } from "@justerp/ui";
import { RotateCcw } from "lucide-react";
import type { JSX } from "react";
import { SHADOW_PRESETS, applyShadowPreset, baseShadowKeys } from "./themeDraft.js";

/** Corner-radius presets: Sharp / Balanced (= base) / Round. */
const RADIUS_PRESETS: { labelKey: string; values: Record<string, string> | null }[] = [
  {
    labelKey: "theme.preset_sharp",
    values: {
      "radius-xs": "0px",
      "radius-sm": "2px",
      "radius-md": "2px",
      "radius-lg": "4px",
      "radius-xl": "6px",
    },
  },
  { labelKey: "theme.preset_balanced", values: null },
  {
    labelKey: "theme.preset_round",
    values: {
      "radius-xs": "0px",
      "radius-sm": "8px",
      "radius-md": "12px",
      "radius-lg": "16px",
      "radius-xl": "24px",
    },
  },
];

interface PresetProps {
  setDraft: (next: (current: ThemeOverride | null) => ThemeOverride | null) => void;
}

/**
 * Corner-radius preset row for the theme editor (issue 109, §17.6).
 * Presets rewrite every radius token at once; the reset button clears
 * them back to the base theme.
 */
export function ThemeRadiusSection({
  setDraft,
  base,
  resolved,
}: PresetProps & { base: ThemeConfig; resolved: ResolvedTheme | null }): JSX.Element {
  const { t } = useI18n();
  return (
    <section aria-labelledby="theme-radius" className="flex flex-col gap-2">
      <h2 id="theme-radius" className="text-sm font-semibold">
        {t("theme.radius_title")}
      </h2>
      <div className="flex flex-wrap gap-2" role="group" aria-label={t("theme.radius_label")}>
        {RADIUS_PRESETS.map((preset) => (
          <Button
            key={preset.labelKey}
            variant="outline"
            size="sm"
            onClick={() =>
              setDraft((current) => {
                if (current === null) return current;
                const radius = { ...(current.radius ?? {}) };
                // eslint-disable-next-line @typescript-eslint/no-dynamic-delete -- removes a key from a local copy of a string-keyed record
                for (const key of Object.keys(base.radius)) delete radius[key];
                if (preset.values !== null) Object.assign(radius, preset.values);
                return { ...current, radius };
              })
            }
          >
            {t(preset.labelKey)}
          </Button>
        ))}
        <Button
          variant="ghost"
          size="sm"
          onClick={() =>
            setDraft((current) => {
              if (current === null) return current;
              const radius = { ...(current.radius ?? {}) };
              // eslint-disable-next-line @typescript-eslint/no-dynamic-delete -- removes a key from a local copy of a string-keyed record
              for (const key of Object.keys(base.radius)) delete radius[key];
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
        {t("theme.current_radius", { value: resolved?.scalars["radius-md"] ?? "…" })}
      </p>
    </section>
  );
}

/**
 * Shadow preset row for the theme editor (issue 109, §17.6).
 * None / Soft / Default (= base) / Strong rewrite every elevation
 * token at once.
 */
export function ThemeElevationSection({
  setDraft,
  base,
}: PresetProps & { base: ThemeConfig }): JSX.Element {
  const { t } = useI18n();
  return (
    <section aria-labelledby="theme-elevation" className="flex flex-col gap-2">
      <h2 id="theme-elevation" className="text-sm font-semibold">
        {t("theme.elevation_title")}
      </h2>
      <div className="flex flex-wrap gap-2" role="group" aria-label={t("theme.elevation_label")}>
        {SHADOW_PRESETS.map((preset) => (
          <Button
            key={preset.labelKey}
            variant="outline"
            size="sm"
            onClick={() =>
              setDraft((current) => {
                if (current === null) return current;
                return applyShadowPreset(current, preset.values, baseShadowKeys(base));
              })
            }
          >
            {t(preset.labelKey)}
          </Button>
        ))}
      </div>
    </section>
  );
}
