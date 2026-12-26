import { afterEach, expect, it, vi } from "vitest";
import { applyTenantTheme } from "./tenantTheme.js";
import { followSystemThemeColor, syncThemeColor } from "./themeColor.js";

afterEach(() => {
  for (const tag of document.head.querySelectorAll('meta[name="theme-color"]')) tag.remove();
  applyTenantTheme("", null);
});

it("gives the browser's bars the title bar colour of the company theme", () => {
  document.head.insertAdjacentHTML(
    "beforeend",
    '<meta name="theme-color" content="old" media="(prefers-color-scheme: light)">' +
      '<meta name="theme-color" content="old" media="(prefers-color-scheme: dark)">',
  );
  const colors = (): (string | null)[] =>
    [...document.head.querySelectorAll('meta[name="theme-color"]')].map((tag) =>
      tag.getAttribute("content"),
    );

  applyTenantTheme(":root { --card: teal; }", "acme");
  expect(colors()).toEqual(["teal", "teal"]);

  // Without a readable colour the shipped ones stay.
  applyTenantTheme("", null);
  syncThemeColor();
  expect(colors()).toEqual(["teal", "teal"]);
});

it("follows the system's switch between light and dark", () => {
  const system = new EventTarget();
  vi.stubGlobal("matchMedia", () => system);
  document.head.insertAdjacentHTML("beforeend", '<meta name="theme-color" content="old">');
  applyTenantTheme(":root { --card: teal; }", "acme");
  followSystemThemeColor();
  const tag = document.head.querySelector<HTMLMetaElement>('meta[name="theme-color"]')!;
  tag.content = "old";

  system.dispatchEvent(new Event("change"));

  expect(tag.content).toBe("teal");
  vi.unstubAllGlobals();
});
