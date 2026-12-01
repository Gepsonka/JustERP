import { MODES, type ContrastRule, type Mode, type ResolvedTheme } from "./types.js";

const HEX = /^#(?:[0-9a-f]{3}|[0-9a-f]{6})$/i;

export function isHexColor(value: string): boolean {
  // `$` matches before a trailing newline (`#fff\n`); reject those.
  return !value.includes("\n") && !value.includes("\r") && HEX.test(value);
}

function channels(hex: string): [number, number, number] {
  const h =
    hex.length === 4
      ? hex
          .slice(1)
          .split("")
          .map((c) => c + c)
          .join("")
      : hex.slice(1);
  return [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16) / 255) as [number, number, number];
}

/** WCAG 2 relative luminance. */
export function luminance(hex: string): number {
  const [r, g, b] = channels(hex).map((c) =>
    c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4,
  ) as [number, number, number];
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

/** WCAG 2 contrast ratio between two hex colors, from 1 to 21. */
export function contrastRatio(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x) as [number, number];
  return (hi + 0.05) / (lo + 0.05);
}

/** Whichever of the candidates reads best on the ground. */
export function bestForeground(ground: string, candidates: string[]): string {
  return candidates.reduce((best, c) =>
    contrastRatio(c, ground) > contrastRatio(best, ground) ? c : best,
  );
}

export interface ContrastFailure {
  mode: Mode;
  text: string;
  on: string;
  ratio: number;
  min: number;
}

export function checkContrast(theme: ResolvedTheme, rules: ContrastRule[]): ContrastFailure[] {
  const failures: ContrastFailure[] = [];
  for (const mode of MODES) {
    const colors = theme.colors[mode];
    for (const rule of rules) {
      for (const on of rule.on) {
        const text = colors[rule.text];
        const ground = colors[on];
        if (!text || !ground) continue;
        const ratio = contrastRatio(text, ground);
        if (ratio < rule.min) failures.push({ mode, text: rule.text, on, ratio, min: rule.min });
      }
    }
  }
  return failures;
}
