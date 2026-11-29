import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import type { Page } from "@playwright/test";
import { expect, test } from "./hermetic.js";

const harborCss = resolve(
  dirname(fileURLToPath(import.meta.url)),
  "../../../packages/ui/themes/examples/harbor.css",
);

/**
 * Mirrors `packages/ui/src/button.tsx`: the same token utilities, so the
 * browser proves what the component renders. (The unit test in ui proves the
 * component uses exactly these classes.)
 */
const buttonShared =
  "inline-flex items-center justify-center rounded-md px-4 py-2 text-sm font-medium border disabled:opacity-50 disabled:pointer-events-none";
const buttonBase = `${buttonShared} bg-background text-foreground border-border`;
const buttonDestructive = `${buttonShared} bg-destructive text-destructive-foreground border-transparent`;

async function probeButton(
  page: Page,
  className: string,
  label: string,
): Promise<{ background: string; color: string; radius: string }> {
  return page.evaluate(
    ([cls, text]) => {
      const button = document.createElement("button");
      // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
      button.className = cls ?? "";
      // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- jsdom and older browsers can lack this API although lib.dom types it as always present
      button.textContent = text ?? "";
      document.body.append(button);
      const style = getComputedStyle(button);
      return {
        background: style.backgroundColor,
        color: style.color,
        radius: style.borderRadius,
      };
    },
    [className, label] as [string, string],
  );
}

async function bodyStyle(page: Page) {
  return page.evaluate(() => {
    const style = getComputedStyle(document.body);
    return {
      background: style.backgroundColor,
      color: style.color,
      fontFamily: style.fontFamily,
    };
  });
}

test.describe("theme tokens", () => {
  test("light mode uses the theme background, foreground and sans font", async ({ page }) => {
    await page.emulateMedia({ colorScheme: "light" });
    await page.goto("/");

    expect(await bodyStyle(page)).toEqual({
      background: "rgb(244, 244, 244)",
      color: "rgb(17, 17, 17)",
      fontFamily: expect.stringContaining("system-ui"),
    });
  });

  test("dark mode follows the OS setting", async ({ page }) => {
    await page.emulateMedia({ colorScheme: "dark" });
    await page.goto("/");

    expect(await bodyStyle(page)).toEqual({
      background: "rgb(0, 0, 0)",
      color: "rgb(237, 237, 237)",
      fontFamily: expect.stringContaining("system-ui"),
    });
  });

  test("data-theme overrides the OS setting both ways", async ({ page }) => {
    await page.emulateMedia({ colorScheme: "light" });
    await page.goto("/");
    await page.evaluate(() => {
      document.documentElement.dataset.theme = "dark";
    });
    expect((await bodyStyle(page)).background).toBe("rgb(0, 0, 0)");

    await page.emulateMedia({ colorScheme: "dark" });
    await page.evaluate(() => {
      document.documentElement.dataset.theme = "light";
    });
    expect(await bodyStyle(page)).toEqual({
      background: "rgb(244, 244, 244)",
      color: "rgb(17, 17, 17)",
      fontFamily: expect.stringContaining("system-ui"),
    });
  });

  test("buttons match the design system in both modes", async ({ page }) => {
    await page.emulateMedia({ colorScheme: "light" });
    await page.goto("/");

    expect(await probeButton(page, buttonBase, "Save")).toEqual({
      background: "rgb(244, 244, 244)",
      color: "rgb(17, 17, 17)",
      radius: "6px",
    });
    expect(await probeButton(page, buttonDestructive, "Delete")).toEqual({
      background: "rgb(184, 50, 31)",
      color: "rgb(255, 255, 255)",
      radius: "6px",
    });

    await page.emulateMedia({ colorScheme: "dark" });
    expect(await probeButton(page, buttonBase, "Save dark")).toEqual({
      background: "rgb(0, 0, 0)",
      color: "rgb(237, 237, 237)",
      radius: "6px",
    });
    expect(await probeButton(page, buttonDestructive, "Delete dark")).toEqual({
      background: "rgb(240, 128, 104)",
      color: "rgb(42, 7, 0)",
      radius: "6px",
    });
  });

  test("keyboard focus shows the shared focus ring", async ({ page }) => {
    await page.emulateMedia({ colorScheme: "light" });
    await page.goto("/");
    await page.evaluate((cls) => {
      const button = document.createElement("button");
      button.className = cls;
      button.textContent = "Focus me";
      document.body.append(button);
    }, buttonBase);

    await page.keyboard.press("Tab");
    const ring = await page.evaluate(() => {
      const style = getComputedStyle(document.activeElement ?? document.body);
      return {
        width: style.outlineWidth,
        color: style.outlineColor,
        offset: style.outlineOffset,
      };
    });
    expect(ring).toEqual({
      width: "2px",
      color: "rgb(11, 97, 104)",
      offset: "2px",
    });
  });

  test("login reads as a page at desktop and phone widths", async ({ page }) => {
    for (const viewport of [
      { width: 1280, height: 800 },
      { width: 375, height: 667 },
    ]) {
      await page.setViewportSize(viewport);
      await page.emulateMedia({ colorScheme: "light" });
      // Signed-out `/` redirects to `/login`; assert the settled page.
      await page.goto("/login");
      await expect(page.locator("main h1")).toBeVisible();

      const layout = await page.evaluate(() => {
        const body = getComputedStyle(document.body);
        const heading = document.querySelector("main h1");
        if (!heading) throw new Error("login heading is missing");
        return {
          bodyFont: Number.parseFloat(body.fontSize),
          headingFont: Number.parseFloat(getComputedStyle(heading).fontSize),
        };
      });
      // Page title, clearly larger than body text. (The login card is
      // centered, so the old placeholder gutter assertions no longer apply.)
      expect(layout.headingFont).toBeGreaterThan(layout.bodyFont);
    }
  });

  test("a tenant theme recolors tokens without code changes", async ({ page }) => {
    await page.emulateMedia({ colorScheme: "light" });
    await page.goto("/");
    await page.addStyleTag({ path: harborCss });
    await page.evaluate(() => {
      document.documentElement.dataset.brand = "harbor";
    });

    const tokens = await page.evaluate(() => {
      const vars = getComputedStyle(document.documentElement);
      const probe = document.createElement("div");
      // Anything consuming tokens (components use the same vars) follows.
      probe.style.backgroundColor = "var(--primary)";
      probe.style.borderRadius = "var(--radius-md)";
      document.body.append(probe);
      const computed = getComputedStyle(probe);
      return {
        primary: vars.getPropertyValue("--primary").trim(),
        radiusMd: vars.getPropertyValue("--radius-md").trim(),
        probeBackground: computed.backgroundColor,
        probeRadius: computed.borderRadius,
      };
    });
    expect(tokens).toEqual({
      primary: "#1d4f91",
      radiusMd: "8px",
      probeBackground: "rgb(29, 79, 145)",
      probeRadius: "8px",
    });
    // Tokens the tenant theme does not override keep the base values.
    expect((await bodyStyle(page)).background).toBe("rgb(244, 244, 244)");
  });
});
