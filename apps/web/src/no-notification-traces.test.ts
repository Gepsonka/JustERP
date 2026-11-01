import { readdirSync, readFileSync, statSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const here = dirname(fileURLToPath(import.meta.url));
const repoRoot = resolve(here, "..", "..", "..");

/**
 * Strict absence for the web kernel (issue #225, ARCHITECTURE.md §9.11):
 * the optional notifications module owns its bell, inbox page, client
 * calls and cache keys, so the kernel packages (`apps/web/src`,
 * `packages/engine-web/src`, `packages/ui/src`) reference none of them.
 * Without the module the `app.header.actions` slot renders nothing and
 * the shell makes no inbox request; this test keeps the kernel from
 * re-growing a hard-wired trace.
 *
 * The patterns name module surface only — the `notifications.send`
 * feature id in comments and the generic slot name are kernel
 * vocabulary and never match.
 */
const FORBIDDEN = [
  "NotificationsBell",
  "NotificationsPage",
  "notificationKeys",
  "useNotifications",
  "useUnreadCount",
  "useMarkNotificationRead",
  "useMarkAllNotificationsRead",
  "useDeleteNotification",
  "useEmailPreference",
  "useSetEmailPreference",
  "listNotifications",
  "getUnreadCount",
  "markNotificationRead",
  "markAllNotificationsRead",
  "deleteNotification",
  "getEmailPreference",
  "setEmailPreference",
  "erp_notifications",
  "module-notifications",
  "/api/v1/notifications",
  "notificationTarget",
  "NOTIFICATION_PAGE_SIZE",
  "UNREAD_POLL_MS",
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
    if (path.endsWith("no-notification-traces.test.ts")) return [];
    if (path.endsWith("no-transfer-traces.test.ts")) return [];
    // The generated module loader (ARCHITECTURE.md §17.5) imports every
    // installed frontend module by design — module wiring, not a trace.
    if (path.endsWith(join("src", "modules", "index.ts"))) return [];
    // The notifications e2e spec exercises the module's own UI with a
    // mocked backend — module coverage, not a kernel trace.
    if (path.endsWith(join("e2e", "notifications.spec.ts"))) return [];
    return [path];
  });
}

describe("kernel ships no notification trace", () => {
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
      // The e2e directory is not part of the shipped kernel; its module
      // spec is excluded above, but guard here in case the walk changes.
      if (path.includes(`${join("apps", "web", "e2e")}${join("", "")}`)) continue;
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
