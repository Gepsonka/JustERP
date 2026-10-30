// Syncs the repository-root files the site renders into a git-ignored
// directory inside apps/docs. The root files stay the single copy; this
// script only stages them for the Docusaurus build (and `start`).
//
// Why a copy instead of pointing a docs instance at the repo root:
// skills/*.md carry agent-harness front matter (`name:`, `description:`)
// that is not valid YAML, so gray-matter (and therefore the docs plugin)
// cannot parse them in place. Copying lets us strip that leading block
// while leaving the root files untouched.

import { copyFileSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const siteDir = dirname(here);
const repoRoot = dirname(dirname(siteDir));
const outDir = join(siteDir, "root-docs");

mkdirSync(join(outDir, "skills"), { recursive: true });

function stripHarnessFrontMatter(text) {
  if (!text.startsWith("---\n")) {
    return text;
  }
  const end = text.indexOf("\n---\n", 4);
  if (end === -1) {
    return text;
  }
  return text.slice(end + 5).replace(/^\n+/, "");
}

const rootFiles = ["README.md", "ARCHITECTURE.md"];
for (const file of rootFiles) {
  copyFileSync(join(repoRoot, file), join(outDir, file));
}

const skills = ["CLEAN_CODE", "DOCS", "FASTAPI", "SUPABASE", "REACT", "FRONTEND_TESTING", "MCP"];
for (const skill of skills) {
  const raw = readFileSync(join(repoRoot, "skills", `${skill}.md`), "utf8");
  writeFileSync(join(outDir, "skills", `${skill}.md`), stripHarnessFrontMatter(raw));
}

console.log("root-docs synced");
