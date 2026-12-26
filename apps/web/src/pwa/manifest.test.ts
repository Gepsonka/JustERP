import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const webDir = resolve(dirname(fileURLToPath(import.meta.url)), "../..");
const read = (path: string): string => readFileSync(resolve(webDir, path), "utf8");

interface Manifest {
  display: string;
  start_url: string;
  scope: string;
  theme_color: string;
  background_color: string;
  icons: { src: string; sizes: string; type: string; purpose?: string }[];
}
const manifest = JSON.parse(read("public/manifest.webmanifest")) as Manifest;

/** Width and height from the PNG header. */
function pngSize(path: string): string {
  const bytes = readFileSync(resolve(webDir, `public${path}`));
  return `${bytes.readUInt32BE(16)}x${bytes.readUInt32BE(20)}`;
}

/** Light and dark value of one token in the generated theme. */
function token(name: string): string[] {
  const css = read("../../packages/ui/src/styles/theme.css");
  return [...css.matchAll(new RegExp(`--${name}: (#[0-9a-f]{6})`, "g"))].map((hit) => hit[1] ?? "");
}

describe("web manifest", () => {
  it("has what browsers require to offer installing the app", () => {
    expect(manifest).toMatchObject({ display: "standalone", start_url: "/", scope: "/" });
    expect(manifest.icons.map((icon) => icon.sizes)).toEqual(
      expect.arrayContaining(["192x192", "512x512"]),
    );
    expect(manifest.icons.some((icon) => icon.purpose === "maskable")).toBe(true);
    expect(read("index.html")).toContain('<link rel="manifest" href="/manifest.webmanifest" />');
  });

  it("ships every icon in the size it declares", () => {
    for (const icon of manifest.icons) expect(pngSize(icon.src)).toBe(icon.sizes);
    expect(pngSize("/icons/apple-touch-icon.png")).toBe("180x180");
  });

  it("uses the colours of the built-in theme", () => {
    const [cardLight, cardDark] = token("card");
    expect(manifest.theme_color).toBe(cardLight);
    expect(manifest.background_color).toBe(token("background")[0]);
    const page = read("index.html");
    expect(page).toContain(`content="${cardLight}" media="(prefers-color-scheme: light)"`);
    expect(page).toContain(`content="${cardDark}" media="(prefers-color-scheme: dark)"`);
  });
});
