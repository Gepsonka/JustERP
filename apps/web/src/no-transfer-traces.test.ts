import { readdirSync, readFileSync, statSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const here = dirname(fileURLToPath(import.meta.url));
const repoRoot = resolve(here, "..", "..", "..");

/**
 * Strict absence for the web kernel (issue #223, ARCHITECTURE.md §9.11):
 * the optional import/export module owns its buttons, dialogs, client
 * calls and cache keys, so the kernel packages (`apps/web/src`,
 * `packages/engine-web/src`, `packages/ui/src`) reference none of them.
 * Without the module the list toolbar slot renders nothing (covered in
 * `src/views/ListView.test.tsx`); this test keeps the kernel from
 * re-growing a hard-wired trace.
 *
 * The patterns name module surface only — drag-and-drop `dataTransfer`
 * and stock transfers are kernel vocabulary and never match.
 */
const FORBIDDEN = [
  "ImportDialog",
  "ExportDialog",
  "TransferJob",
  "transferKeys",
  "previewImport",
  "runImport",
  "importJob",
  "downloadImportErrors",
  "startExport",
  "exportJob",
  "downloadExport",
  "usePreviewImport",
  "useRunImport",
  "useTransferJob",
  "useStartExport",
  "saveDownloadedFile",
  "RunImportOptions",
  "RunImportResult",
  "StartExportOptions",
  "StartExportResult",
  "ImportPreview",
  "transfer_job",
  "erp_import_export",
  "import_export",
  "module-import-export",
  "/api/v1/import/",
  "/api/v1/export/",
  "/api/v1/import_export",
];

function sourceFiles(dir: string): string[] {
  return readdirSync(dir).flatMap((entry) => {
    const path = join(dir, entry);
    if (statSync(path).isDirectory()) {
      if (entry === "node_modules") return [];
      return sourceFiles(path);
    }
    if (!/\.(ts|tsx)$/.test(path)) return [];
    if (path.endsWith(".test.ts") || path.endsWith(".test.tsx")) return [];
    if (path.endsWith("no-transfer-traces.test.ts")) return [];
    // The generated module loader (ARCHITECTURE.md §17.5) imports every
    // installed frontend module by design — module wiring, not a trace.
    if (path.endsWith(join("src", "modules", "index.ts"))) return [];
    return [path];
  });
}

describe("kernel ships no import/export trace", () => {
  it("finds no module reference in the kernel web packages", () => {
    const roots = [
      join(repoRoot, "apps", "web", "src"),
      join(repoRoot, "packages", "engine-web", "src"),
      join(repoRoot, "packages", "ui", "src"),
    ];
    const files = roots.flatMap(sourceFiles);
    expect(files.length).toBeGreaterThan(0);
    const violations: string[] = [];
    for (const path of files) {
      const lines = readFileSync(path, "utf8").split("\n");
      lines.forEach((line, index) => {
        for (const token of FORBIDDEN) {
          if (line.includes(token)) {
            violations.push(`${path}:${index + 1}: kernel references ${token}`);
            break;
          }
        }
      });
    }
    expect(violations).toEqual([]);
  });
});
