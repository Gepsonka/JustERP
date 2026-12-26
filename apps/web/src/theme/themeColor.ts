/**
 * Browser and system bars around the app (`<meta name="theme-color">`).
 *
 * `index.html` ships one tag per colour scheme with the built-in colours,
 * for the first paint. As soon as the user's mode or a tenant theme applies,
 * the colour the title bar really has replaces them.
 */
export function syncThemeColor(): void {
  const color = getComputedStyle(document.documentElement).getPropertyValue("--card").trim();
  if (color === "") return;
  const tags = document.head.querySelectorAll<HTMLMetaElement>('meta[name="theme-color"]');
  for (const tag of tags) tag.content = color;
}

/** Follow the system's light/dark switch while the app is open. */
export function followSystemThemeColor(): void {
  if (typeof window.matchMedia !== "function") return;
  window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", syncThemeColor);
}
