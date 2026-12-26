const TABBABLE = "input, button, select, textarea, a[href], [tabindex]";

/**
 * Moves the focus to the next (`1`) or previous (`-1`) control of the page,
 * as Tab would from `from`. For controls whose popover sits elsewhere in the
 * document, where the browser's own Tab would start from the wrong place.
 */
export function moveFocus(from: HTMLElement, direction: 1 | -1): void {
  const candidates = [...document.querySelectorAll<HTMLElement>(TABBABLE)].filter(
    (element) => element.tabIndex >= 0 && !element.hasAttribute("data-radix-focus-guard"),
  );
  const start = candidates.indexOf(from);
  if (start === -1) return;
  for (let at = start + direction; at >= 0 && at < candidates.length; at += direction) {
    const candidate = candidates[at];
    // A hidden or disabled control does not take the focus: try the next one.
    candidate?.focus();
    if (candidate !== undefined && document.activeElement === candidate) {
      if (candidate instanceof HTMLInputElement) candidate.select();
      return;
    }
  }
}
