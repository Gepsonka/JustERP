// Fails the docs build when a page under public/ is unreachable from the
// site navigation. Docusaurus builds unlisted pages without complaint, so
// without this check an orphaned guide (e.g. a page missing from
// sidebars-public.ts and from every link) regresses silently.
//
// Reachability starts at the sidebar doc ids plus the public landing page
// and follows Markdown links transitively: a page counts as reachable when
// a reader can click from the nav to it, including via an index page such
// as api-reference/index.md.

import { readdirSync, readFileSync, existsSync } from "node:fs";
import { dirname, join, resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const siteDir = dirname(here);
const publicDir = join(siteDir, "public");

function listMarkdown(dir) {
  const out = [];
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const full = join(dir, entry.name);
    if (entry.isDirectory()) {
      out.push(...listMarkdown(full));
    } else if (entry.name.endsWith(".md")) {
      out.push(full);
    }
  }
  return out;
}

// Doc id for a file under public/, e.g. public/modules/crm.md -> modules/crm.
function docIdOf(file) {
  return file
    .slice(publicDir.length + 1)
    .replace(/\.md$/, "")
    .split(sep)
    .join("/");
}

function fileOfDocId(id) {
  const direct = join(publicDir, ...id.split("/")) + ".md";
  if (existsSync(direct)) {
    return direct;
  }
  const index = join(publicDir, ...id.split("/"), "index.md");
  return existsSync(index) ? index : null;
}

// Sidebar doc ids: every quoted string in sidebars-public.ts that names an
// existing page. Labels ("Administration") never match a file and are ignored.
function sidebarDocIds() {
  const text = readFileSync(join(siteDir, "sidebars-public.ts"), "utf8");
  const ids = new Set();
  for (const match of text.matchAll(/["']([A-Za-z0-9_\-/]+)["']/g)) {
    if (fileOfDocId(match[1])) {
      ids.add(match[1]);
    }
  }
  return ids;
}

// Markdown link targets in a page that resolve to a public/ doc id.
function linkedDocIds(file) {
  const text = readFileSync(file, "utf8");
  const ids = new Set();
  for (const match of text.matchAll(/\[[^\]]*\]\(([^)\s]+)\)/g)) {
    let target = match[1].split("#")[0];
    if (
      !target ||
      target.startsWith("http:") ||
      target.startsWith("https:") ||
      target.startsWith("mailto:")
    ) {
      continue;
    }
    let resolved = null;
    if (target.startsWith("/")) {
      // Site-absolute: only same-instance links stay under public/.
      resolved = fileOfDocId(target.replace(/^\//, ""));
    } else if (target.endsWith(".md")) {
      resolved = resolve(dirname(file), target);
      if (!resolved.startsWith(publicDir + sep)) {
        continue;
      }
    } else {
      continue;
    }
    if (resolved && existsSync(resolved) && resolved.endsWith(".md")) {
      ids.add(docIdOf(resolved));
    }
    // Targets outside public/ (internal docs, /root) belong to other docs
    // instances; broken-link checking for those is the Docusaurus build.
  }
  return ids;
}

const allFiles = listMarkdown(publicDir);
const allIds = new Set(allFiles.map(docIdOf));

const visited = new Set();
const queue = [...sidebarDocIds(), "index"];
while (queue.length > 0) {
  const id = queue.pop();
  if (visited.has(id) || !allIds.has(id)) {
    continue;
  }
  visited.add(id);
  for (const next of linkedDocIds(join(publicDir, ...id.split("/")) + ".md")) {
    if (!visited.has(next)) {
      queue.push(next);
    }
  }
}

const orphaned = [...allIds].filter((id) => !visited.has(id));
if (orphaned.length > 0) {
  console.error("Orphaned public docs pages (unreachable from the sidebar or the landing page):");
  for (const id of orphaned.sort()) {
    console.error(`  - public/${id}.md`);
  }
  console.error("Link the page from sidebars-public.ts, public/index.md, or a reachable page.");
  process.exit(1);
}
console.error(`public docs coverage ok: ${visited.size}/${allIds.size} pages reachable`);
