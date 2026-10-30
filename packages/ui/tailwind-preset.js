/**
 * Shared Tailwind preset for every JustERP frontend package.
 *
 * Maps the design tokens from `themes/justerp.theme.json` (compiled to
 * `src/styles/theme.css`) onto Tailwind utilities, following the shadcn/ui
 * convention. Every value here is a `var(--…)` reference: no literal colors,
 * radii, shadows or fonts, so utilities and tokens can never disagree and a
 * tenant theme (`:root[data-brand="…"]`) recolors utilities without rebuilds.
 *
 * Dark mode follows the same rules as the theme: the OS setting applies
 * unless `<html data-theme="light|dark">` overrides it (see `src/theme/css.ts`).
 */
/** Reference a theme token; the only value shape allowed in this preset. */
const token = (name) => `var(--${name})`;

const colors = {
  background: token("background"),
  foreground: token("foreground"),
  card: {
    DEFAULT: token("card"),
    foreground: token("card-foreground"),
  },
  popover: {
    DEFAULT: token("popover"),
    foreground: token("popover-foreground"),
  },
  muted: {
    DEFAULT: token("muted"),
    foreground: token("muted-foreground"),
  },
  secondary: {
    DEFAULT: token("secondary"),
    foreground: token("secondary-foreground"),
  },
  accent: {
    DEFAULT: token("accent"),
    foreground: token("accent-foreground"),
  },
  primary: {
    DEFAULT: token("primary"),
    foreground: token("primary-foreground"),
    soft: token("primary-soft"),
    "soft-foreground": token("primary-soft-foreground"),
  },
  highlight: {
    DEFAULT: token("highlight"),
    foreground: token("highlight-foreground"),
  },
  border: token("border"),
  "border-strong": token("border-strong"),
  overlay: token("overlay"),
  input: token("input"),
  ring: token("ring"),
  destructive: {
    DEFAULT: token("destructive"),
    foreground: token("destructive-foreground"),
  },
  success: {
    DEFAULT: token("success"),
    foreground: token("success-foreground"),
    soft: token("success-soft"),
    "soft-foreground": token("success-soft-foreground"),
  },
  warning: {
    DEFAULT: token("warning"),
    foreground: token("warning-foreground"),
    soft: token("warning-soft"),
    "soft-foreground": token("warning-soft-foreground"),
  },
  info: {
    DEFAULT: token("info"),
    foreground: token("info-foreground"),
    soft: token("info-soft"),
    "soft-foreground": token("info-soft-foreground"),
  },
  danger: {
    soft: token("danger-soft"),
    "soft-foreground": token("danger-soft-foreground"),
  },
  sidebar: {
    DEFAULT: token("sidebar"),
    foreground: token("sidebar-foreground"),
    accent: token("sidebar-accent"),
    "accent-foreground": token("sidebar-accent-foreground"),
    border: token("sidebar-border"),
  },
  chart: {
    1: token("chart-1"),
    2: token("chart-2"),
    3: token("chart-3"),
    4: token("chart-4"),
    5: token("chart-5"),
    6: token("chart-6"),
  },
};

const borderRadius = {
  xs: token("radius-xs"),
  sm: token("radius-sm"),
  md: token("radius-md"),
  lg: token("radius-lg"),
  xl: token("radius-xl"),
  full: token("radius-full"),
};

const boxShadow = {
  xs: token("shadow-xs"),
  sm: token("shadow-sm"),
  md: token("shadow-md"),
  lg: token("shadow-lg"),
};

const fontFamily = {
  sans: [token("font-sans")],
  mono: [token("font-mono")],
};

/** Page gutters and stack gaps come from the spacing tokens. */
const spacing = {
  1: token("space-1"),
  2: token("space-2"),
  3: token("space-3"),
  4: token("space-4"),
  6: token("space-6"),
  8: token("space-8"),
};

/**
 * `dark:` follows the same rules as the theme (see `src/theme/css.ts`): the OS
 * dark scheme applies unless `<html data-theme="light">` opts out, and
 * `<html data-theme="dark">` forces dark regardless of the OS. A custom
 * `variant` list replaces the built-in `dark` variant, so `dark:` utilities
 * and the tokens switch on exactly the same conditions and never disagree.
 */
const darkMode = [
  "variant",
  [
    '@media (prefers-color-scheme: dark) { :root:not([data-theme="light"]) & }',
    ':root[data-theme="dark"] &',
  ],
];

/** Animations for Radix-driven shadcn/ui primitives (dialog, sheet, dropdown). */
const keyframes = {
  "accordion-down": {
    from: { height: "0" },
    to: { height: "var(--radix-accordion-content-height)" },
  },
  "accordion-up": {
    from: { height: "var(--radix-accordion-content-height)" },
    to: { height: "0" },
  },
};

const animation = {
  "accordion-down": "accordion-down 0.2s ease-out",
  "accordion-up": "accordion-up 0.2s ease-out",
};

/** @type {import("tailwindcss").Config} */
export default {
  darkMode,
  theme: {
    extend: {
      colors,
      borderRadius,
      boxShadow,
      fontFamily,
      spacing,
      keyframes,
      animation,
    },
  },
  plugins: [require("tailwindcss-animate")],
};
