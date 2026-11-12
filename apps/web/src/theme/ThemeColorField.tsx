import type { JSX } from "react";
import { Button, Input } from "@justerp/ui";
import { RotateCcw } from "lucide-react";
import { useI18n } from "@justerp/engine";
import type { Mode } from "@justerp/ui";
import { toColorInput } from "./themeDraft.js";

const MODES: Mode[] = ["light", "dark"];

interface ThemeColorFieldProps {
  token: string;
  /** Layer values (what the admin set); empty string inherits. */
  raw: { light?: string; dark?: string };
  /** Effective values after the tenant/base merge (placeholders, swatches). */
  effective: { light?: string; dark?: string };
  customized: boolean;
  onSetColor: (token: string, mode: Mode, value: string) => void;
  onResetToken: (token: string) => void;
}

/**
 * One brand-color row of the theme editor (issue 109, §17.6): a light
 * and a dark hex field with a native color swatch each. The text field
 * shows the layer value (empty inherits); the effective merged color
 * shows as the placeholder and paints the swatch.
 */
export function ThemeColorField({
  token,
  raw,
  effective,
  customized,
  onSetColor,
  onResetToken,
}: ThemeColorFieldProps): JSX.Element {
  const { t } = useI18n();
  return (
    <div
      role="group"
      aria-label={t("theme.color_group", { token })}
      className="flex flex-col gap-2 rounded-lg border p-3"
    >
      <div className="flex items-center justify-between gap-2">
        <span className="text-sm font-medium">{token}</span>
        <Button
          variant="ghost"
          size="sm"
          disabled={!customized}
          onClick={() => onResetToken(token)}
          aria-label={t("theme.reset_token", { token })}
        >
          <RotateCcw className="size-4" aria-hidden="true" />
          {t("theme.reset_one")}
        </Button>
      </div>
      {MODES.map((mode) => {
        const rawValue = raw[mode] ?? "";
        const effectiveValue = effective[mode] ?? "";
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
              value={toColorInput(effectiveValue === "" ? rawValue : effectiveValue)}
              onChange={(event) => onSetColor(token, mode, event.target.value)}
            />
            <Input
              className="min-w-0 flex-1 font-mono text-xs"
              value={rawValue}
              placeholder={effectiveValue === "" ? undefined : effectiveValue}
              aria-label={t("theme.color_value", { token, mode, alias: "{alias}" })}
              onChange={(event) => onSetColor(token, mode, event.target.value)}
            />
          </div>
        );
      })}
    </div>
  );
}
