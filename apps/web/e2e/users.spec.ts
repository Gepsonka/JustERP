import type { Page, Route } from "@playwright/test";
import { stubAuth } from "./auth-stubs.js";
import {
  stubBrandingEmpty,
  stubFeatureVerdicts,
  stubFrontendModulesEmpty,
  stubLanguagesEnglish,
  stubStringsEmpty,
  stubTenantThemeDefault,
} from "./fixtures.js";
import { expect, test } from "./hermetic.js";

/** Hermetic user-management flows (issue 215): admin directory, invite, profile, accept. */

function json(
  route: Route,
  status: number,
  body: unknown,
  headers?: Record<string, string>,
): Promise<void> {
  return route.fulfill({
    status,
    contentType: "application/json",
    headers,
    body: JSON.stringify(body),
  });
}

const MEMBER = {
  id: "user-2",
  email: "member@test.example",
  display_name: "Member",
  is_active: true,
  user_type: "system",
  roles: ["Sales User"],
  role_ids: ["role-2"],
  role_profiles: [],
  role_profile_ids: [],
  module_profiles: [],
  module_profile_ids: [],
  last_sign_in_at: "2026-10-30T10:00:00Z",
  member_since: "2026-10-01T10:00:00Z",
  deactivated_at: null,
};
const ADMIN_MEMBER = {
  ...MEMBER,
  id: "user-1",
  email: "admin@test.example",
  display_name: "Admin",
  roles: ["Tenant Admin"],
  role_ids: ["role-1"],
};
const ASSIGNABLES = {
  roles: [
    { id: "role-1", name: "Tenant Admin" },
    { id: "role-2", name: "Sales User" },
  ],
  role_profiles: [],
  module_profiles: [],
};

async function installBackend(
  page: Page,
  seen?: { patchBodies: unknown[]; deactivated?: boolean },
): Promise<void> {
  await stubAuth(page);
  await page.route("**/api/v1/me", async (route) =>
    json(route, 200, {
      user_id: "user-1",
      tenant_id: "tenant-1",
      roles: ["Tenant Admin"],
    }),
  );
  await page.route("**/api/v1/session/tenants", async (route) =>
    json(route, 200, [{ id: "tenant-1", name: "Acme", slug: "acme", current: true }]),
  );
  await page.route("**/api/v1/meta/navigation", async (route) =>
    json(route, 200, { navigation: [] }),
  );
  await page.route("**/api/v1/meta/theme/mode", async (route) =>
    json(route, 200, { mode: "system" }),
  );
  // The catch-all registers first: Playwright matches the most recently
  // registered route first, so specifics below must come after it.
  await page.route("**/api/v1/users**", async (route) => {
    const url = new URL(route.request().url());
    if (url.pathname === "/api/v1/users") {
      return json(route, 200, { users: [ADMIN_MEMBER, MEMBER], total: 2 });
    }
    return route.fallback();
  });
  await page.route("**/api/v1/users/assignables", async (route) => json(route, 200, ASSIGNABLES));
  await page.route("**/api/v1/users/invite", async (route) =>
    json(route, 201, {
      id: "inv-1",
      email: "new@test.example",
      status: "pending",
      role_ids: ["role-2"],
      role_names: ["Sales User"],
      role_profile_id: null,
      role_profile_name: null,
      module_profile_id: null,
      module_profile_name: null,
      user_type: "system",
      email_sent: true,
      expires_at: null,
      created_at: null,
      accepted_at: null,
    }),
  );
  await page.route("**/api/v1/invitations**", async (route) => {
    const url = new URL(route.request().url());
    // Specific invitation routes below win (later registrations take
    // precedence); only the bare list endpoint answers here.
    if (url.pathname !== "/api/v1/invitations") return route.fallback();
    return json(route, 200, { invitations: [], total: 0 });
  });
  await page.route("**/api/v1/users/user-2/sessions", async (route) =>
    json(route, 200, { user_id: "user-2", last_sign_in_at: null, sessions: [] }),
  );
  await page.route("**/api/v1/users/user-2/deactivate", async (route) => {
    if (seen) seen.deactivated = true;
    return json(route, 200, { ...MEMBER, is_active: false });
  });
  await page.route("**/api/v1/users/user-2", async (route) =>
    json(route, 200, seen?.deactivated === true ? { ...MEMBER, is_active: false } : MEMBER),
  );
  await page.route("**/api/v1/profile", async (route) => {
    if (route.request().method() === "PATCH") {
      const body = route.request().postDataJSON() as Record<string, unknown>;
      seen?.patchBodies.push(body);
      return json(route, 200, {
        id: "user-1",
        email: "admin@test.example",
        display_name: (body.display_name as string | null) ?? "Admin",
        user_type: "system",
        roles: ["Tenant Admin"],
        language: (body.language as string | null) ?? null,
        time_zone: (body.time_zone as string | null) ?? null,
        default_company_id: null,
        last_sign_in_at: null,
      });
    }
    return json(route, 200, {
      id: "user-1",
      email: "admin@test.example",
      display_name: "Admin",
      user_type: "system",
      roles: ["Tenant Admin"],
      language: null,
      time_zone: null,
      default_company_id: null,
      last_sign_in_at: null,
    });
  });
  await page.route("**/api/v1/invitations/pending", async (route) =>
    json(route, 200, [
      {
        invitation_id: "inv-1",
        tenant_id: "tenant-1",
        tenant_name: "Acme",
        tenant_slug: "acme",
        roles: ["Sales User"],
        role_profile_name: null,
        user_type: "system",
        expires_at: null,
        created_at: null,
      },
    ]),
  );
  await page.route("**/api/v1/invitations/accept", async (route) =>
    json(route, 200, { tenant_id: "tenant-1" }),
  );
  // Cross-cutting shell endpoints probed on boot (issue #306): without
  // these the requests fall through to a real server and 401 the token.
  // Theme mode already has a specific stub above; the rest are absent here.
  await stubFeatureVerdicts(page);
  await stubFrontendModulesEmpty(page);
  await stubBrandingEmpty(page);
  await stubTenantThemeDefault(page);
  await stubLanguagesEnglish(page);
  await stubStringsEmpty(page);
}

async function signIn(page: Page, next: string): Promise<void> {
  // Land on the first page each flow visits (issue #306): the default
  // landing (`/app/core.Company`) has no hermetic backend here, so those
  // requests would fall through to a real server and 401 the fake token,
  // racing the flow's next navigation back to `/login`.
  await page.goto(`/login?next=${encodeURIComponent(next)}`);
  await page.getByLabel(/email/i).fill("test@example.com");
  await page.getByLabel(/password/i).fill("secret");
  await page.getByRole("button", { name: "Sign in" }).click();
  // The sign-in navigates away from /login once the session syncs;
  // later gotos must wait for it or they race RequireAuth back to /login.
  await expect(page).not.toHaveURL(/\/login/, { timeout: 10000 });
  await page.waitForURL(`**${next}`);
}

async function runAdminFlow(page: Page, width: number, scheme: "light" | "dark") {
  await page.emulateMedia({ colorScheme: scheme });
  await page.setViewportSize({ width, height: 800 });
  await installBackend(page, { patchBodies: [], deactivated: false });
  await signIn(page, "/app/admin/users");
  await expect(page.getByRole("heading", { name: "Users" })).toBeVisible();
  await expect(page.getByText("member@test.example")).toBeVisible();
  await expect(page.getByRole("table").first().getByText("Active").first()).toBeVisible();

  // Invite dialog sends the invite.
  await page.getByRole("button", { name: "Invite user" }).click();
  await page.getByLabel("Email").fill("new@test.example");
  await page.getByLabel("Sales User").check();
  await page.getByRole("button", { name: "Send invite" }).click();
  await expect(page.getByText("Member", { exact: true })).toBeVisible();

  // Member detail shows roles, sessions and the danger zone.
  await page.getByRole("link", { name: "Member" }).click();
  await expect(page.getByText("member@test.example")).toBeVisible();
  await expect(page.getByText(/Effective roles: Sales User/)).toBeVisible();
  await expect(page.getByText("No active sessions.")).toBeVisible();

  // Deactivate behind the confirm dialog.
  await page.getByRole("button", { name: "Deactivate" }).click();
  await page
    .getByRole("alertdialog")
    .getByRole("button", { name: /^Deactivate$/ })
    .click();
  await expect(page.getByText("Inactive")).toBeVisible();
}

test("admin user management on desktop (light)", async ({ page }) => {
  await runAdminFlow(page, 1280, "light");
});

test("admin user management on desktop (dark)", async ({ page }) => {
  await runAdminFlow(page, 1280, "dark");
});

test("admin user management at 375px (light)", async ({ page }) => {
  await runAdminFlow(page, 375, "light");
});

test("admin user management at 375px (dark)", async ({ page }) => {
  await runAdminFlow(page, 375, "dark");
});

async function runProfileFlow(page: Page, width: number, scheme: "light" | "dark") {
  await page.emulateMedia({ colorScheme: scheme });
  await page.setViewportSize({ width, height: 800 });
  const seen: { patchBodies: unknown[] } = { patchBodies: [] };
  await installBackend(page, seen);
  await signIn(page, "/app/profile");
  await expect(page.getByRole("heading", { name: "Your profile" })).toBeVisible();
  await page.getByLabel("Display name").fill("Renamed");
  await page.getByRole("button", { name: "Save profile" }).click();
  await expect(page.getByLabel("Display name")).toHaveValue("Renamed");
  expect(seen.patchBodies).toHaveLength(1);
  expect(seen.patchBodies[0]).toMatchObject({ display_name: "Renamed" });
}

test("self-service profile on desktop (light)", async ({ page }) => {
  await runProfileFlow(page, 1280, "light");
});

test("self-service profile at 375px (dark)", async ({ page }) => {
  await runProfileFlow(page, 375, "dark");
});

async function runAcceptFlow(page: Page, width: number, scheme: "light" | "dark") {
  await page.emulateMedia({ colorScheme: scheme });
  await page.setViewportSize({ width, height: 800 });
  await installBackend(page);
  await signIn(page, "/accept-invitation");
  await expect(page.getByRole("heading", { name: "Accept your invitation" })).toBeVisible();
  await expect(page.getByText("Acme")).toBeVisible();
  await page.getByRole("button", { name: "Accept and join" }).click();
  await expect(page).toHaveURL("/");
}

test("accept invitation on desktop (light)", async ({ page }) => {
  await runAcceptFlow(page, 1280, "light");
});

test("accept invitation at 375px (dark)", async ({ page }) => {
  await runAcceptFlow(page, 375, "dark");
});
/** Set-password links (invitation, recovery) post their token to the auth sidecar. */
async function stubResetPassword(page: Page, bodies: unknown[]): Promise<void> {
  await page.route("**/auth/reset-password**", async (route) => {
    bodies.push(route.request().postDataJSON());
    await json(route, 200, { status: true });
  });
}

async function runInvitationLinkFlow(page: Page, width: number, scheme: "light" | "dark") {
  await page.emulateMedia({ colorScheme: scheme });
  await page.setViewportSize({ width, height: 800 });
  await installBackend(page);
  const bodies: unknown[] = [];
  // Signed out, then the link's token alone signs the invitee in.
  await stubAuth(page, { invitationToken: "e2e-invite", invitationBodies: bodies });
  await page.goto("/accept-invitation?token=e2e-invite");
  await expect(page.getByLabel("Your email address")).toHaveCount(0);
  await page.getByLabel("Choose a password").fill("invited-secret-1");
  await page.getByRole("button", { name: "Set password and continue" }).click();
  await expect(page.getByText("Acme")).toBeVisible();
  expect(bodies).toEqual([{ token: "e2e-invite", newPassword: "invited-secret-1" }]);
  await page.getByRole("button", { name: "Accept and join" }).click();
  await expect(page).toHaveURL("/");
}

test("a used invitation link shows the error and signs nobody in", async ({ page }) => {
  await installBackend(page);
  await stubAuth(page, { invitationToken: "e2e-invite" });
  await page.goto("/accept-invitation?token=e2e-used");
  await page.getByLabel("Choose a password").fill("invited-secret-1");
  await page.getByRole("button", { name: "Set password and continue" }).click();
  await expect(page.getByRole("alert")).toContainText("Invalid token");
  await expect(page.getByText("Acme")).toHaveCount(0);
});

test("invitation link sets a password, then joins (desktop light)", async ({ page }) => {
  await runInvitationLinkFlow(page, 1280, "light");
});

test("invitation link sets a password, then joins (375px dark)", async ({ page }) => {
  await runInvitationLinkFlow(page, 375, "dark");
});

test("recovery link saves a new password and returns to sign-in", async ({ page }) => {
  await installBackend(page);
  const bodies: unknown[] = [];
  await stubResetPassword(page, bodies);
  await page.goto("/reset-password?token=e2e-recovery");
  await expect(page.getByRole("heading", { name: "Choose a new password" })).toBeVisible();
  await page.getByLabel("New password", { exact: true }).fill("recovered-secret-1");
  await page.getByRole("button", { name: "Save password" }).click();
  await expect(page.getByRole("heading", { name: "Sign in to JustERP" })).toBeVisible();
  expect(bodies).toEqual([{ token: "e2e-recovery", newPassword: "recovered-secret-1" }]);
});
