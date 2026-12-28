/**
 * Theme build: config file -> CSS custom properties, with a contrast check.
 *
 *   pnpm --filter @justerp/ui build:theme                      write src/styles/theme.css and erp-core's copy from themes/justerp.theme.json
 *   pnpm --filter @justerp/ui build:theme --check              fail if one of the two is out of date
 *   pnpm --filter @justerp/ui build:theme --theme <file>       validate a user theme and print its CSS
 *
 * User-theme examples are committed next to their config so E2E can load
 * them without a backend; regenerate after touching the engine or a config:
 *
 *   (cd packages/ui && pnpm exec vite-node scripts/build-theme.ts -- \
 *     --theme themes/examples/harbor.theme.json > themes/examples/harbor.css)
 *
 * (`tests/theme-examples.test.ts` fails when a committed example is stale.)
 *   pnpm --filter @justerp/ui build:theme --tokens <out.json>  export the default theme as a design-system token list
 */
import { copyFileSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import {
  checkContrast,
  resolveTheme,
  themeToCss,
  ThemeError,
  type ThemeConfig,
  type ThemeOverride,
} from "../src/theme/index.js";

const PKG = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const BASE_PATH = resolve(PKG, "themes/justerp.theme.json");
const CSS_PATH = resolve(PKG, "src/styles/theme.css");
/** The server needs the theme where this package isn't installed. */
const SERVER_PATH = resolve(PKG, "../erp-core/src/erp_core/metadata/justerp.theme.json");

function arg(flag: string): string | undefined {
  const i = process.argv.indexOf(flag);
  return i >= 0 ? process.argv[i + 1] : undefined;
}

function fail(message: string): never {
  console.error(message);
  process.exit(1);
}

const base = JSON.parse(readFileSync(BASE_PATH, "utf8")) as ThemeConfig;
const overridePath = arg("--theme");
const override = overridePath
  ? (JSON.parse(readFileSync(overridePath, "utf8")) as ThemeOverride)
  : undefined;

let theme;
try {
  theme = resolveTheme(base, override);
} catch (e) {
  if (e instanceof ThemeError) fail(`Invalid theme:\n${e.message}`);
  throw e;
}

const failures = checkContrast(theme, base.contrast);
if (failures.length) {
  fail(
    `Contrast check failed:\n${failures
      .map((f) => `  ${f.mode}: ${f.text} on ${f.on} is ${f.ratio.toFixed(2)}:1, needs ${f.min}:1`)
      .join("\n")}`,
  );
}

const css = themeToCss(theme, { isDefault: !override });
const tokensOut = arg("--tokens");

if (override) {
  process.stdout.write(css);
} else if (tokensOut) {
  const usage = (group: Record<string, { usage?: string }>, name: string) =>
    group[name]?.usage ?? "";
  const list = (group: "radius" | "borderWidth" | "spacing" | "opacity") =>
    Object.entries(base[group]).map(([name, t]) => ({
      name,
      value: t.value,
      usage: t.usage ?? "",
    }));
  const tokens = {
    name: base.name,
    version: 1,
    color: {
      themes: [
        { id: "light", name: "Light" },
        { id: "dark", name: "Dark" },
      ],
      tokens: Object.entries(base.colors).map(([name, t]) => ({
        name,
        value: { light: t.light, dark: t.dark },
        usage: usage(base.colors, name),
      })),
    },
    type: { fonts: [], families: base.fonts, groups: [] },
    spacing: { note: "4px base.", tokens: list("spacing") },
    radius: {
      note: "Small, squared-off corners for a dense UI; pills only for status and toggles.",
      tokens: list("radius"),
    },
    borderWidth: {
      note: "1px everywhere; 2px marks selection and focus.",
      tokens: list("borderWidth"),
    },
    shadow: {
      note: "Borders carry structure; shadows only lift floating layers.",
      tokens: Object.entries(base.shadow).map(([name, t]) => ({
        name,
        value: { light: t.light, dark: t.dark },
        usage: t.usage ?? "",
      })),
    },
    opacity: { tokens: list("opacity") },
    meta: { source: "packages/ui/themes/justerp.theme.json" },
  };
  writeFileSync(tokensOut, `${JSON.stringify(tokens, null, 2)}\n`);
  console.log(`wrote ${tokensOut}`);
} else if (process.argv.includes("--check")) {
  if (readFileSync(CSS_PATH, "utf8") !== css)
    fail("src/styles/theme.css is out of date: run `pnpm --filter @justerp/ui build:theme`");
  if (readFileSync(SERVER_PATH, "utf8") !== readFileSync(BASE_PATH, "utf8"))
    fail(`${SERVER_PATH} is out of date: run \`pnpm --filter @justerp/ui build:theme\``);
  console.log("theme.css and the server's copy are up to date");
} else {
  writeFileSync(CSS_PATH, css);
  copyFileSync(BASE_PATH, SERVER_PATH);
  console.log(`wrote ${CSS_PATH} and ${SERVER_PATH}`);
}
