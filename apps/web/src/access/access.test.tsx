import { useSessionStore } from "@justerp/engine";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import { server } from "../test/msw/server.js";
import { renderWithProviders } from "../test/render.js";
import { AccessLayout } from "./AccessLayout.js";
import { InspectorPage } from "./InspectorPage.js";
import { MatrixPage } from "./MatrixPage.js";
import { RolesPage } from "./RolesPage.js";
import { ShareDialog } from "./ShareDialog.js";
import { UserPermissionsPage } from "./UserPermissionsPage.js";

const ADMIN = { tenantId: "tenant-1", userId: "user-1", roles: ["Tenant Admin"] as string[] };

const NAVIGATION = {
  navigation: [{ section: "Selling", label: "Customers", path: "/app/crm.Customer" }],
};

const ROLES = [
  {
    id: "role-admin",
    name: "Tenant Admin",
    description: null,
    desk_access: true,
    standard: true,
    member_count: 1,
    created_at: "2026-01-01T00:00:00Z",
  },
  {
    id: "role-staff",
    name: "Warehouse Staff",
    description: "Moves boxes",
    desk_access: false,
    standard: false,
    member_count: 0,
    created_at: "2026-01-01T00:00:00Z",
  },
];

const RIGHTS = [
  "read",
  "write",
  "create",
  "delete",
  "submit",
  "cancel",
  "amend",
  "email",
  "report",
  "import",
  "export",
  "print",
  "share",
  "set_user_permissions",
];

function rightsGrant(overrides: Record<string, boolean> = {}): Record<string, boolean> {
  return Object.fromEntries(RIGHTS.map((right) => [right, overrides[right] ?? false]));
}

const MATRIX = {
  entity: "crm.Customer",
  rights: RIGHTS,
  roles: ROLES,
  cells: [
    {
      role: "Tenant Admin",
      permlevel: 0,
      if_owner: false,
      module: rightsGrant({ read: true, write: true, create: true, delete: true }),
      tenant: null,
      effective: rightsGrant({ read: true, write: true, create: true, delete: true }),
    },
  ],
};

interface MatrixPutBody {
  entity: string;
  role: string;
  permlevel: number;
  if_owner: boolean;
  rights: Record<string, boolean>;
}

interface SharePostBody {
  entity_key: string;
  document_id: string;
  shared_with_user_id?: string | null;
}

function stubAccessBackend(): {
  seenPut: () => MatrixPutBody | null;
  seenShare: () => SharePostBody | null;
} {
  let seenPut: MatrixPutBody | null = null;
  let seenShare: SharePostBody | null = null;
  server.use(
    http.get("/api/v1/meta/navigation", () => HttpResponse.json(NAVIGATION)),
    http.get("/api/v1/access/users", () =>
      HttpResponse.json({
        items: [{ id: "user-2", label: "Sam Seller", roles: ["Warehouse Staff"] }],
      }),
    ),
    http.get("/api/v1/access/roles", () => HttpResponse.json(ROLES)),
    http.post("/api/v1/access/roles", async ({ request }) =>
      HttpResponse.json(
        {
          id: "role-new",
          standard: false,
          member_count: 0,
          created_at: "",
          desk_access: true,
          ...((await request.json()) as { name: string }),
        },
        { status: 201 },
      ),
    ),
    http.get("/api/v1/access/matrix", () => HttpResponse.json(MATRIX)),
    http.put("/api/v1/access/matrix/cells", async ({ request }) => {
      seenPut = (await request.json()) as MatrixPutBody;
      return HttpResponse.json({ reset: false, entity: "crm.Customer" });
    }),
    http.delete("/api/v1/access/matrix/cells", () =>
      HttpResponse.json({ reset: true, entity: "crm.Customer" }),
    ),
    http.get("/api/v1/permissions/inspect", () =>
      HttpResponse.json({
        user_id: "user-2",
        entity_key: "crm.Customer",
        right: "read",
        document_id: null,
        allowed: true,
        layers: [
          { layer: "module_profile", effect: "neutral", detail: {} },
          { layer: "role_rights", effect: "allow", detail: { granting_roles: ["Sales User"] } },
        ],
      }),
    ),
    http.get("/api/v1/shares", () => HttpResponse.json([])),
    http.post("/api/v1/shares", async ({ request }) => {
      const payload = (await request.json()) as {
        entity_key: string;
        document_id: string;
        shared_with_user_id?: string | null;
      };
      seenShare = payload;
      return HttpResponse.json({ id: "share-1", ...payload }, { status: 201 });
    }),
    http.delete("/api/v1/shares/:id", () => new HttpResponse(null, { status: 204 })),
  );
  return { seenPut: () => seenPut, seenShare: () => seenShare };
}

function signInAsAdmin(): void {
  useSessionStore.getState().setSession(ADMIN);
}

describe("AccessLayout", () => {
  it("shows a 403 message to non-admins and tabs to admins", async () => {
    const { unmount } = renderWithProviders(<AccessLayout />);
    expect(
      screen.getByRole("alert", { name: "Access management unavailable" }),
    ).toBeInTheDocument();
    unmount();

    server.use(http.get("/api/v1/meta/navigation", () => HttpResponse.json(NAVIGATION)));
    renderWithProviders(<AccessLayout />);
    signInAsAdmin();
    expect(await screen.findByRole("link", { name: "Permission matrix" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Inspector" })).toHaveAttribute(
      "href",
      "/app/admin/access/inspector",
    );
  });
});

describe("RolesPage", () => {
  it("lists roles with standard marking and member counts", async () => {
    stubAccessBackend();
    renderWithProviders(<RolesPage />);
    signInAsAdmin();

    expect(await screen.findByText("Warehouse Staff")).toBeInTheDocument();
    expect(screen.getByLabelText("Tenant Admin is a standard role")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Delete Tenant Admin" })).toBeDisabled();
  });

  it("names the roles that come with the app in the user's language", async () => {
    stubAccessBackend();
    renderWithProviders(<RolesPage />, { language: "hu" });
    signInAsAdmin();

    const row = (await screen.findByText("Bérlői adminisztrátor")).closest("tr");
    // The name that workflows go by stays next to it.
    expect(row).toHaveTextContent("Tenant Admin");
    expect(screen.getAllByText("Warehouse Staff")).toHaveLength(1);
  });

  it("creates a custom role with desk access", async () => {
    stubAccessBackend();
    const user = userEvent.setup();
    renderWithProviders(<RolesPage />);
    signInAsAdmin();
    await screen.findByText("Warehouse Staff");

    await user.click(screen.getByRole("button", { name: "Create role" }));
    await user.type(screen.getByLabelText("Name"), "Counter Staff");
    await user.click(screen.getByRole("button", { name: "Create role" }));
    await waitFor(() => expect(screen.queryByLabelText("Name")).not.toBeInTheDocument());
  });
});

describe("MatrixPage", () => {
  it("renders the module default and previews a draft edit", async () => {
    stubAccessBackend();
    const user = userEvent.setup();
    renderWithProviders(<MatrixPage />);
    signInAsAdmin();

    const writeBox = await screen.findByRole("checkbox", {
      name: "Tenant Admin, level 0, write",
    });
    expect(writeBox).toBeChecked();

    await user.click(writeBox);
    expect(writeBox).not.toBeChecked();
    expect(await screen.findByText("Preview (1)")).toBeInTheDocument();
    expect(screen.getByRole("listitem")).toHaveTextContent("write");
  });

  it("explains the ceiling when a draft exceeds the module grant", async () => {
    stubAccessBackend();
    const user = userEvent.setup();
    renderWithProviders(<MatrixPage />);
    signInAsAdmin();

    const amendBox = await screen.findByRole("checkbox", {
      name: "Tenant Admin, level 0, amend",
    });
    await user.click(amendBox);
    expect(await screen.findByRole("alert")).toHaveTextContent(/never granted amend/);
    expect(screen.getByRole("button", { name: "Save Tenant Admin level 0" })).toBeDisabled();
  });

  it("saves a tightened cell and reloads the override", async () => {
    const { seenPut } = stubAccessBackend();
    const user = userEvent.setup();
    renderWithProviders(<MatrixPage />);
    signInAsAdmin();

    const deleteBox = await screen.findByRole("checkbox", {
      name: "Tenant Admin, level 0, delete",
    });
    await user.click(deleteBox);
    await user.click(screen.getByRole("button", { name: "Save Tenant Admin level 0" }));
    await waitFor(() => {
      const body = seenPut();
      expect(body).not.toBeNull();
      expect(body!.rights.delete).toBe(false);
    });
  });

  it("moves between cells with arrow keys", async () => {
    stubAccessBackend();
    const user = userEvent.setup();
    renderWithProviders(<MatrixPage />);
    signInAsAdmin();

    const readBox = await screen.findByRole("checkbox", {
      name: "Tenant Admin, level 0, read",
    });
    readBox.focus();
    await user.keyboard("{ArrowRight}");
    expect(screen.getByRole("checkbox", { name: "Tenant Admin, level 0, write" })).toHaveFocus();
    await user.keyboard("{ArrowLeft}");
    expect(readBox).toHaveFocus();
  });
});

describe("InspectorPage", () => {
  it("shows the verdict with one entry per layer", async () => {
    stubAccessBackend();
    const user = userEvent.setup();
    renderWithProviders(<InspectorPage />);
    signInAsAdmin();

    const memberSelect = screen.getByLabelText("Member");
    await within(memberSelect).findByText("Sam Seller");
    await user.selectOptions(memberSelect, "user-2");
    await user.selectOptions(screen.getByLabelText("Entity"), "crm.Customer");
    await user.click(screen.getByRole("button", { name: "Inspect" }));

    expect(await screen.findByText("Verdict: allowed")).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Role rights" })).toHaveTextContent("allow");
    expect(screen.getByText("granting_roles", { exact: false })).toBeInTheDocument();
  });
});

describe("UserPermissionsPage", () => {
  it("gives the focus back when a dialog closes, also when its row is gone", async () => {
    const base = "/api/v1/access/user-permissions";
    const rule = {
      id: "rule-1",
      user_id: "user-2",
      entity_key: "crm.Customer",
      value: "customer-1",
      apply_to_all: true,
      entities: [],
      is_default: false,
      created_at: "2026-01-01T00:00:00Z",
    };
    const rules = [rule];
    server.use(
      http.get("/api/v1/meta/navigation", () => HttpResponse.json(NAVIGATION)),
      http.get("/api/v1/access/users", () => HttpResponse.json({ items: [] })),
      http.get(base, () => HttpResponse.json(rules)),
      http.delete(`${base}/:id`, () => {
        rules.length = 0;
        return new HttpResponse(null, { status: 204 });
      }),
    );
    signInAsAdmin();
    const user = userEvent.setup();
    renderWithProviders(<UserPermissionsPage />);
    const add = await screen.findByRole("button", { name: "Add User Permission" });
    const remove = screen.getByRole("button", { name: /crm\.Customer/ });
    for (const button of [add, remove]) {
      await user.click(button);
      expect(button).not.toHaveFocus();
      await user.keyboard("{Escape}");
      await waitFor(() => expect(button).toHaveFocus());
    }

    await user.click(remove);
    await user.click(
      within(screen.getByRole("alertdialog")).getByRole("button", { name: "Remove restriction" }),
    );
    await waitFor(() => expect(remove).not.toBeInTheDocument());
    expect(add).toHaveFocus();
  });
});

describe("ShareDialog", () => {
  it("lists shares and shares with the whole tenant", async () => {
    const { seenShare } = stubAccessBackend();
    const user = userEvent.setup();
    renderWithProviders(
      <ShareDialog entity="crm.Customer" documentId="doc-1" open onOpenChange={() => {}} />,
    );
    signInAsAdmin();

    expect(await screen.findByText("Not shared with anyone yet.")).toBeInTheDocument();
    await user.click(screen.getByLabelText("Share with everyone in the tenant"));
    await user.click(screen.getByRole("button", { name: "Share" }));
    await waitFor(() => {
      expect(seenShare()).toMatchObject({ shared_with_user_id: null });
    });
  });

  it("revokes a share with confirm", async () => {
    const live = [
      {
        id: "share-9",
        entity_key: "crm.Customer",
        document_id: "doc-1",
        shared_with_user_id: null,
        can_write: false,
        can_submit: false,
        can_share: false,
        created_by: null,
        created_at: "",
      },
    ];
    server.use(
      http.get("/api/v1/meta/navigation", () => HttpResponse.json(NAVIGATION)),
      http.get("/api/v1/access/users", () => HttpResponse.json({ items: [] })),
      http.get("/api/v1/shares", () => HttpResponse.json(live)),
      http.delete("/api/v1/shares/:id", ({ params }) => {
        const index = live.findIndex((share) => share.id === params.id);
        if (index >= 0) live.splice(index, 1);
        return new HttpResponse(null, { status: 204 });
      }),
    );
    const user = userEvent.setup();
    renderWithProviders(
      <ShareDialog entity="crm.Customer" documentId="doc-1" open onOpenChange={() => {}} />,
    );
    signInAsAdmin();

    await screen.findByRole("button", { name: "Revoke this share" });
    await user.click(screen.getByRole("button", { name: "Revoke this share" }));
    const dialog = await screen.findByRole("alertdialog");
    await user.click(within(dialog).getByRole("button", { name: "Revoke share" }));
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: "Revoke this share" })).not.toBeInTheDocument(),
    );
  });
});
