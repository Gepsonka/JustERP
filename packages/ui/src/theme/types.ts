/** Theme config: the source of truth for every design token (packages/ui/themes/*.theme.json). */

export type Mode = "light" | "dark";
export const MODES: readonly Mode[] = ["light", "dark"];

/** A value that may differ per mode. A plain string applies to both modes. */
export type PerMode = string | Partial<Record<Mode, string>>;

export interface ColorToken {
  light: string;
  dark: string;
  usage?: string;
}

export interface ValueToken {
  value: string;
  usage?: string;
}

export interface ShadowToken {
  light: string;
  dark: string;
  usage?: string;
}

export interface ContrastRule {
  text: string;
  on: string[];
  min: number;
  why?: string;
}

/** The base theme: every token defined, with usage notes and contrast rules. */
export interface ThemeConfig {
  id: string;
  name: string;
  description?: string;
  colors: Record<string, ColorToken>;
  radius: Record<string, ValueToken>;
  borderWidth: Record<string, ValueToken>;
  shadow: Record<string, ShadowToken>;
  spacing: Record<string, ValueToken>;
  opacity: Record<string, ValueToken>;
  fonts: Record<string, string>;
  contrast: ContrastRule[];
}

/** A user theme: overrides on top of a base theme. Only known tokens can be overridden. */
export interface ThemeOverride {
  id: string;
  name: string;
  extends: string;
  description?: string;
  colors?: Record<string, PerMode>;
  radius?: Record<string, string>;
  borderWidth?: Record<string, string>;
  shadow?: Record<string, PerMode>;
  spacing?: Record<string, string>;
  opacity?: Record<string, string>;
  fonts?: Record<string, string>;
}

/** A theme with aliases resolved and every value concrete, ready for CSS. */
export interface ResolvedTheme {
  id: string;
  name: string;
  colors: Record<Mode, Record<string, string>>;
  shadow: Record<Mode, Record<string, string>>;
  /** Mode-independent lengths and numbers: radius, border widths, spacing, opacity. */
  scalars: Record<string, string>;
  fonts: Record<string, string>;
}

export interface ThemeIssue {
  path: string;
  message: string;
}

export class ThemeError extends Error {
  constructor(readonly issues: ThemeIssue[]) {
    super(issues.map((i) => `${i.path}: ${i.message}`).join("\n"));
    this.name = "ThemeError";
  }
}
