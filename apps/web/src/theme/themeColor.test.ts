import { afterEach, expect, it } from "vitest";
import { applyTenantTheme } from "./tenantTheme.js";
import { syncThemeColor } from "./themeColor.js";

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
