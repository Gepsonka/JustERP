import type { KeyboardEvent } from "react";

/** Commands of a row's menu; each has a shortcut that works from its cells. */
export type RowCommand = "open" | "duplicate" | "up" | "down" | "remove";

const MAC = typeof navigator !== "undefined" && /mac|iphone|ipad/i.test(navigator.userAgent);

/** The shortcuts as the menu shows them. */
export const SHORTCUTS: Record<RowCommand, string> = {
  open: MAC ? "⌥↩" : "Alt+Enter",
  duplicate: MAC ? "⌘D" : "Ctrl+D",
  up: MAC ? "⌥↑" : "Alt+↑",
  down: MAC ? "⌥↓" : "Alt+↓",
  remove: MAC ? "⌃⇧⌫" : "Ctrl+Shift+Backspace",
};

type Keys = Pick<KeyboardEvent, "key" | "altKey" | "ctrlKey" | "metaKey" | "shiftKey">;

/** The row command a key press stands for. */
export function rowCommand({ key, altKey, ctrlKey, metaKey, shiftKey }: Keys): RowCommand | null {
  if (altKey) {
    // AltGr reports Ctrl+Alt: it types letters and is no shortcut.
    if (ctrlKey || metaKey || shiftKey) return null;
    if (key === "Enter") return "open";
    if (key === "ArrowUp") return "up";
    return key === "ArrowDown" ? "down" : null;
  }
  // Not Cmd: Cmd+Shift+Backspace opens "Clear browsing data" in Chrome.
  if (ctrlKey && shiftKey && key === "Backspace") return "remove";
  if ((ctrlKey || metaKey) && !shiftKey && key.toLowerCase() === "d") return "duplicate";
  return null;
}

/** Shift+F10 or the menu key. */
export function opensMenu({ key, shiftKey }: Keys): boolean {
  return key === "ContextMenu" || (key === "F10" && shiftKey);
}

/**
 * Whether Up and Down are free to change the row: a date and a choice need
 * them for themselves.
 */
export function arrowsLeaveControl(control: HTMLElement): boolean {
  if (control instanceof HTMLInputElement) return control.type === "text";
  return control.role === "checkbox" || control.getAttribute("aria-haspopup") !== "listbox";
}
