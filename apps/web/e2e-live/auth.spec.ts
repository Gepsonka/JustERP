import { spawnSync } from "node:child_process";
import { randomBytes } from "node:crypto";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { expect, test, type Page } from "@playwright/test";
import { pilotEmail, pilotPassword, readPilot, signIn } from "./helpers.js";
import { SmtpSink } from "./smtp-sink.js";
import { stackEnv } from "./stack-env.js";

/**
 * Identity flows against the live auth sidecar (issue #327): invitation
 * acceptance with a new password, sign-out and sign-in, password change,
 * email change, tenant switching and global sign-out, all through the UI.
 *
 * Mail goes to an in-process SMTP sink on `LIVE_SMTP_PORT`; the sidecar
 * must have been started with `JUSTERP_SMTP_HOST=127.0.0.1`,
 * `JUSTERP_SMTP_PORT=$LIVE_SMTP_PORT` and `JUSTERP_SMTP_USE_STARTTLS=false`.
 * Without that port the specs skip (CI sets it, so they always run there).
 */
const pilot = readPilot();
const smtpPort = Number(process.env.LIVE_SMTP_PORT ?? "0");
const repoRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..", "..", "..");

const run = randomBytes(4).toString("hex");
const invitee = { email: `live-${run}@test.example`, password: `first-${run}-pass` };
const newPassword = `second-${run}-pass`;
const renamedEmail = `renamed-${run}@test.example`;
const secondTenant = { slug: `live-b-${run}`, name: `Live B ${run}` };

/** Run a Python snippet in the repo env against the stack's databases; returns its stdout. */
function python(lines: string[], ...args: string[]): string {
  const result = spawnSync(
    "uv",
    ["run", "--all-packages", "--all-groups", "python", "-c", lines.join("\n"), ...args],
    {
      cwd: repoRoot,
      env: { ...process.env, DATABASE_URL: stackEnv("DATABASE_URL") },
      encoding: "utf8",
    },
  );
  if (result.status !== 0) throw new Error(`sql failed: ${result.stderr}`);
  return result.stdout.trim();
}

/** Owner-level SQL on the main database, for set-up and clean-up only (never assertions on UI state). */
function sql(statement: string, ...args: string[]): void {
  python(
    [
      "import asyncio, os, sys, asyncpg",
      "async def main():",
      "    conn = await asyncpg.connect(os.environ['DATABASE_URL'])",
      "    try:",
      "        await conn.execute(sys.argv[1], *sys.argv[2:])",
      "    finally:",
      "        await conn.close()",
      "asyncio.run(main())",
    ],
    statement,
    ...args,
  );
}

/**
 * The sign-in user's id for an address, from the identity database (issue
 * #362: the sidecar's tables live next to, not in, the main database).
 */
function identityUserId(email: string): string {
  return python(
    [
      "import asyncio, sys, asyncpg",
      "from erp_core.identity import identity_database_url",
      "async def main():",
      "    conn = await asyncpg.connect(identity_database_url())",
      "    try:",
      "        found = await conn.fetchval('SELECT id FROM identity.\"user\" WHERE email = $1', sys.argv[1])",
      "        print(found or '')",
      "    finally:",
      "        await conn.close()",
      "asyncio.run(main())",
    ],
    email,
  );
}

/** Delete a sign-in user and its kernel user row (which cascades into its memberships). */
function deleteIdentityUser(email: string): void {
  const id = identityUserId(email);
  if (id === "") return;
  python(
    [
      "import asyncio, os, sys, asyncpg",
      "from erp_core.identity import identity_database_url",
      "async def main():",
      "    identity = await asyncpg.connect(identity_database_url())",
      "    try:",
      "        await identity.execute('DELETE FROM identity.\"user\" WHERE id = $1::uuid', sys.argv[1])",
      "    finally:",
      "        await identity.close()",
      "    conn = await asyncpg.connect(os.environ['DATABASE_URL'])",
      "    try:",
      "        await conn.execute('DELETE FROM core.\"user\" WHERE id = $1::uuid', sys.argv[1])",
      "    finally:",
      "        await conn.close()",
      "asyncio.run(main())",
    ],
    id,
  );
}

async function signOut(page: Page): Promise<void> {
  await page.getByRole("button", { name: "Sign out" }).last().click();
  await expect(page.getByRole("heading", { name: "Sign in to JustERP" })).toBeVisible();
}

test.describe.configure({ mode: "serial" });

test.describe("identity through the auth sidecar", () => {
  const sink = new SmtpSink();

  test.skip(pilot.skipped, "live stack absent");
  test.skip(smtpPort === 0, "LIVE_SMTP_PORT is not set (the sidecar has no mail sink)");

  test.beforeAll(async () => {
    await sink.start(smtpPort);
  });

  test.afterAll(async () => {
    await sink.close();
    for (const email of [invitee.email, renamedEmail]) {
      deleteIdentityUser(email);
    }
    sql(
      "DELETE FROM core.user_role WHERE tenant_id IN (SELECT id FROM core.tenant WHERE slug = $1)",
      secondTenant.slug,
    );
    sql(
      "DELETE FROM core.role WHERE tenant_id IN (SELECT id FROM core.tenant WHERE slug = $1)",
      secondTenant.slug,
    );
    sql(
      "DELETE FROM core.tenant_member WHERE tenant_id IN (SELECT id FROM core.tenant WHERE slug = $1)",
      secondTenant.slug,
    );
    sql("DELETE FROM core.tenant WHERE slug = $1", secondTenant.slug);
  });

  test("an invitee sets a password from the email and joins the tenant", async ({ page }) => {
    // The pilot tenant has many roles: the invite dialog needs a tall viewport.
    await page.setViewportSize({ width: 1280, height: 1200 });
    await signIn(page, pilotEmail(pilot, "Tenant Admin"), pilotPassword());
    await page.goto("/app/admin/users");
    await page.getByRole("button", { name: "Invite user" }).click();
    await page.getByLabel("Email").fill(invitee.email);
    await page.getByLabel("Sales User", { exact: true }).check();
    await page.getByRole("button", { name: "Send invite" }).click();
    const link = await sink.linkFor(invitee.email);
    expect(link).toContain("/accept-invitation?token=");
    await signOut(page);

    await page.goto(link);
    // The link's token alone identifies the invitee: no email field.
    await expect(page.getByLabel("Your email address")).toHaveCount(0);
    await page.getByLabel("Choose a password").fill(invitee.password);
    await page.getByRole("button", { name: "Set password and continue" }).click();
    await page.getByRole("button", { name: "Accept and join" }).click();
    await expect(page).not.toHaveURL(/accept-invitation|login/);
    await expect(page.getByRole("button", { name: "Sign out" }).last()).toBeVisible();
  });

  test("signs out and back in with the new password", async ({ page }) => {
    await signIn(page, invitee.email, invitee.password);
    await signOut(page);
    await page.getByLabel("Email").fill(invitee.email);
    await page.getByLabel("Password").fill("not-the-password");
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(page.getByRole("alert")).toContainText("Invalid email or password");
    await signIn(page, invitee.email, invitee.password);
  });

  test("changes the password with the current one", async ({ page }) => {
    await signIn(page, invitee.email, invitee.password);
    await page.goto("/app/profile");
    await page.getByLabel("Current password").fill(invitee.password);
    await page.getByLabel("New password").fill(newPassword);
    await page.getByRole("button", { name: "Change" }).first().click();
    await expect(page.getByText("Password changed.")).toBeVisible();
    await signOut(page);
    await signIn(page, invitee.email, newPassword);
  });

  test("switches to a second tenant", async ({ page }) => {
    sql(
      "INSERT INTO core.tenant (name, slug) VALUES ($1, $2)",
      secondTenant.name,
      secondTenant.slug,
    );
    sql(
      "INSERT INTO core.role (tenant_id, name) SELECT id, 'Tenant Admin' FROM core.tenant WHERE slug = $1",
      secondTenant.slug,
    );
    sql(
      "INSERT INTO core.user_role (tenant_id, user_id, role_id)" +
        " SELECT t.id, $2::uuid, r.id FROM core.tenant t" +
        " JOIN core.role r ON r.tenant_id = t.id WHERE t.slug = $1",
      secondTenant.slug,
      identityUserId(invitee.email),
    );
    await signIn(page, invitee.email, newPassword);
    const tokens: string[] = [];
    page.on("request", (request) => {
      const header = request.headers().authorization;
      if (request.url().includes("/api/v1/me") && header !== undefined) tokens.push(header);
    });
    // The shell shows the active tenant's id in full in the title.
    const activeTenant = page.getByLabel("Active company").first();
    await expect(activeTenant).toHaveAttribute("title", /.+/);
    const before = (await activeTenant.getAttribute("title")) ?? "";
    await page.getByRole("button", { name: "Switch company" }).first().click();
    await page.getByRole("radio", { name: new RegExp(secondTenant.name) }).check();
    await page.getByRole("button", { name: "Switch", exact: true }).click();
    await expect(page.getByText("Company switched")).toBeVisible();
    await expect(activeTenant).not.toHaveAttribute("title", before);
    // The fresh access token carries the tenant the shell now shows
    // (the engine's token claims re-read the stored active tenant).
    const claims = JSON.parse(
      Buffer.from((tokens.at(-1) ?? "").split(".")[1] ?? "", "base64url").toString("utf8"),
    ) as { tenant_id?: string };
    await expect(activeTenant).toHaveAttribute("title", claims.tenant_id ?? "missing");
  });

  test("changes the email after both addresses confirm", async ({ page }) => {
    await signIn(page, invitee.email, newPassword);
    await page.goto("/app/profile");
    await page.getByLabel("New email").fill(renamedEmail);
    await page.getByRole("button", { name: "Change" }).last().click();
    await expect(page.getByText(/Confirmation sent to your current address/)).toBeVisible();
    // Step 1: the current address confirms (and so learns about the change).
    await page.goto(await sink.linkFor(invitee.email));
    // Step 2: the new address verifies; only then does the email change.
    await page.goto(await sink.linkFor(renamedEmail));
    await page.goto("/app/profile");
    await signOut(page);
    await signIn(page, renamedEmail, newPassword);
  });

  test("signs out everywhere", async ({ page, browser }) => {
    const other = await browser.newContext();
    const otherPage = await other.newPage();
    await signIn(otherPage, renamedEmail, newPassword);
    await signIn(page, renamedEmail, newPassword);

    await page.goto("/app/profile");
    await page.getByRole("button", { name: "Sign out everywhere" }).click();
    await expect(page.getByRole("heading", { name: "Sign in to JustERP" })).toBeVisible();

    await otherPage.reload();
    await expect(otherPage.getByRole("heading", { name: "Sign in to JustERP" })).toBeVisible();
    await other.close();
  });
});
