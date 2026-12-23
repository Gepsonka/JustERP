/**
 * Schema drift: the identity tables BetterAuth expects (for the sidecar's
 * real options and plugins) must match the identity-database migration
 * that creates them, column for column. The sidecar never migrates at runtime,
 * so a plugin or field added without a migration fails here instead of in
 * production.
 */
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { getAuthTables } from "better-auth/db";
import { describe, expect, it } from "vitest";
import { authOptions } from "../src/auth.ts";
import { IDENTITY_SCHEMA, snakeCase } from "../src/schema.ts";
import { testSettings } from "./helpers.ts";

const MIGRATION = fileURLToPath(
  new URL("../../../db/identity/migrations/0001_identity.sql", import.meta.url),
);

/** Map of table name to its column names, parsed from the migration. */
function migrationTables(sql: string): Map<string, Set<string>> {
  const tables = new Map<string, Set<string>>();
  const pattern = new RegExp(
    `create table ${IDENTITY_SCHEMA}\\.("?)(\\w+)\\1 \\(([\\s\\S]*?)\\n\\);`,
    "g",
  );
  for (const match of sql.matchAll(pattern)) {
    const [, , table, body] = match;
    const columns = new Set<string>();
    for (const line of (body ?? "").split("\n")) {
      const column = /^\s+(\w+)\s+\w/.exec(line)?.[1];
      if (column !== undefined && column !== "constraint") columns.add(column);
    }
    tables.set(table ?? "", columns);
  }
  return tables;
}

/** Map of table name to column names BetterAuth will read and write. */
function expectedTables(): Map<string, Set<string>> {
  const tables = new Map<string, Set<string>>();
  for (const table of Object.values(getAuthTables(authOptions(testSettings())))) {
    const columns = new Set<string>(["id"]);
    for (const [key, field] of Object.entries(table.fields)) {
      columns.add(field.fieldName ?? key);
    }
    tables.set(table.modelName, columns);
  }
  return tables;
}

describe("identity schema", () => {
  const migration = migrationTables(readFileSync(MIGRATION, "utf8"));
  const expected = expectedTables();

  it("creates exactly the tables BetterAuth uses", () => {
    expect([...migration.keys()].sort()).toEqual([...expected.keys()].sort());
  });

  it.each([...expected.keys()])("table %s has the columns BetterAuth expects", (table) => {
    expect([...(migration.get(table) ?? [])].sort()).toEqual(
      [...(expected.get(table) ?? [])].sort(),
    );
  });

  it("maps every field onto a snake_case column", () => {
    for (const [table, columns] of expected) {
      for (const column of columns) {
        expect(column, `${table}.${column}`).toMatch(/^[a-z][a-z_]*$/);
      }
    }
  });

  it("converts camelCase field names to snake_case", () => {
    expect(snakeCase("accessTokenExpiresAt")).toBe("access_token_expires_at");
    expect(snakeCase("email")).toBe("email");
  });
});
