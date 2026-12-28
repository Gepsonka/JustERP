/**
 * The lint rule that refuses `import.meta.env` in the shared packages and module frontends
 * (issue #622), run with the repository's own configuration.
 */
import { fileURLToPath } from "node:url";
import { ESLint } from "eslint";
import { beforeAll, describe, expect, it } from "vitest";

const root = fileURLToPath(new URL("../../..", import.meta.url));

/** Linted under the name of a real file: the type-aware rules need one from a project. */
const SHARED = "packages/ui/src/components/icon.tsx";
const MODULE = "modules/crm/frontend/src/index.ts";
const APP = "apps/web/src/main.tsx";

describe("the lint rule on import.meta.env", () => {
  let eslint: ESLint;

  beforeAll(() => {
    eslint = new ESLint({ cwd: root });
  });

  async function refused(code: string, file: string): Promise<boolean> {
    const [result] = await eslint.lintText(code, { filePath: `${root}${file}` });
    if (result === undefined) throw new Error(`${file} was not linted`);
    const fatal = result.messages.find((message) => message.fatal === true);
    if (fatal !== undefined) throw new Error(fatal.message);
    return result.messages.some((message) => message.ruleId === "no-restricted-syntax");
  }

  it.each([
    "export const dev = import.meta.env.DEV;",
    'export const dev = import.meta["env"].DEV;',
    "export const dev = (import.meta as { env?: { DEV?: boolean } }).env?.DEV;",
    "export const { env } = import.meta;",
  ])(
    "refuses %s",
    async (code) => {
      expect(await refused(code, SHARED)).toBe(true);
      expect(await refused(code, MODULE)).toBe(true);
    },
    60_000,
  );

  it("leaves import.meta.glob and the app's own code alone", async () => {
    expect(await refused('export const all = import.meta.glob("./*.json");', MODULE)).toBe(false);
    expect(await refused("export const dev = import.meta.env.DEV;", APP)).toBe(false);
  }, 60_000);
});
