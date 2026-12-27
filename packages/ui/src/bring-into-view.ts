/**
 * Use it as the `ref` of a message that answers a click further down, or of
 * one below the screen of a phone: a new message scrolls into view.
 */
export function bringIntoView(message: HTMLElement | null): void {
  message?.scrollIntoView({ block: "center" });
}
