import type { ServiceAccount, ServiceAccountRecordType } from "@justerp/engine";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it, vi } from "vitest";
import { customerMeta } from "../test/fixtures.js";
import { server } from "../test/msw/server.js";
import { renderWithProviders } from "../test/render.js";
import { ServiceAccountsPage } from "./ServiceAccountsPage.js";

const ACCOUNTS = "/api/v1/access/service-accounts";
const SECRET = "jerp_sa_shown-only-once";

const RECORD_TYPES: ServiceAccountRecordType[] = [
  {
    entity: "sales.SalesOrder",
    module: "sales",
    label: "Sales orders",
    actions: ["read", "create", "write", "submit", "cancel", "amend"],
    field_levels: [1],
  },
  {
    entity: "crm.Customer",
    module: "crm",
    label: "Customers",
    actions: ["read", "create"],
    field_levels: [],
  },
];

function account(values: Partial<ServiceAccount> = {}): ServiceAccount {
  return {
    id: "account-1",
    user_id: "identity-1",
    name: "Web shop",
    description: null,
    enabled: true,
    scopes: [{ entity: "sales.SalesOrder", actions: ["read", "create"], field_levels: [] }],
    limits: [],
    granted_by: "user-1",
    granted_by_name: "Ada Admin",
    not_in_effect: {},
    secrets: [],
    created_at: "2026-03-01T08:00:00Z",
    version: 3,
    ...values,
  };
}

function liveSecret(id: string, hint: string): ServiceAccount["secrets"][number] {
  return {
    id,
    hint,
    created_at: "2026-03-01T08:00:00Z",
    created_by: "user-1",
    created_by_name: "Ada Admin",
    expires_at: null,
    last_used_at: null,
  };
}

interface SeenRequest {
  method: string;
  path: string;
  body: unknown;
}

/** A backend with these accounts that records every write. */
function backend(accounts: ServiceAccount[]): SeenRequest[] {
  const seen: SeenRequest[] = [];
  async function record(request: Request): Promise<void> {
    const text = await request.text();
    seen.push({
      method: request.method,
      path: new URL(request.url).pathname.replace(ACCOUNTS, ""),
      body: text === "" ? null : JSON.parse(text),
    });
  }
  server.use(
    http.get(ACCOUNTS, () => HttpResponse.json({ items: accounts })),
    http.get(`${ACCOUNTS}/record-types`, () => HttpResponse.json({ items: RECORD_TYPES })),
    http.post(ACCOUNTS, async ({ request }) => {
      await record(request);
      const created = account({ id: "account-new", name: "New shop" });
      accounts.push(created);
      return HttpResponse.json(created, { status: 201 });
    }),
    http.patch(`${ACCOUNTS}/:id`, async ({ request }) => {
      await record(request);
      return HttpResponse.json(accounts[0]);
    }),
    http.delete(`${ACCOUNTS}/:id`, async ({ request }) => {
      await record(request);
      return new HttpResponse(null, { status: 204 });
    }),
    http.post(`${ACCOUNTS}/:id/secrets`, async ({ request }) => {
      await record(request);
      return HttpResponse.json(
        { id: "secret-new", client_id: "account-1", client_secret: SECRET, expires_at: null },
        { status: 201 },
      );
    }),
    http.delete(`${ACCOUNTS}/:id/secrets/:secret`, async ({ request }) => {
      await record(request);
      return new HttpResponse(null, { status: 204 });
    }),
  );
  return seen;
}

describe("ServiceAccountsPage", () => {
  it("says what an account may do, and what is not in effect", async () => {
    backend([
      account({
        scopes: [
          { entity: "sales.SalesOrder", actions: ["read", "create", "submit"], field_levels: [1] },
        ],
        limits: [{ entity: "crm.Customer", values: ["customer-1"] }],
        not_in_effect: { "sales.SalesOrder": ["submit", "level 1"] },
      }),
      account({ id: "account-2", name: "Old shop", enabled: false, scopes: [] }),
    ]);
    renderWithProviders(<ServiceAccountsPage />);

    const shop = await screen.findByRole("region", { name: "Web shop" });
    expect(shop).toHaveTextContent("Sales orders: Read, Create, Submit, and Fields of level 1");
    expect(shop).toHaveTextContent("Limited to certain records of Customers (1).");
    expect(shop).toHaveTextContent("Sales orders: Submit and Fields of level 1");
    const old = screen.getByRole("region", { name: "Old shop" });
    expect(old).toHaveTextContent("Disabled");
    expect(old).toHaveTextContent("No scopes: the account can do nothing.");
  });

  it("creates an account with scopes, then offers its secret", async () => {
    const seen = backend([]);
    const user = userEvent.setup();
    renderWithProviders(<ServiceAccountsPage />);

    await user.click(await screen.findByRole("button", { name: "New account" }));
    const dialog = screen.getByRole("dialog");
    await user.type(within(dialog).getByLabelText("Name"), "New shop");
    await user.selectOptions(within(dialog).getByLabelText("Add a record type"), "Sales orders");
    const scope = within(dialog).getByRole("group", { name: "Sales orders" });
    // Only what the caller holds is offered; reading always belongs to it.
    expect(within(scope).getByLabelText("Read")).toBeDisabled();
    expect(within(scope).queryByLabelText("Export")).not.toBeInTheDocument();
    await user.click(within(scope).getByLabelText("Amend"));
    expect(within(scope).getByLabelText("Create")).toBeChecked();
    await user.click(within(scope).getByLabelText("Create"));
    expect(within(scope).getByLabelText("Amend")).not.toBeChecked();
    await user.click(within(scope).getByLabelText("Create"));
    await user.click(within(dialog).getByRole("button", { name: "Save account" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(seen).toEqual([
      {
        method: "POST",
        path: "",
        body: {
          name: "New shop",
          description: "",
          scopes: [{ entity: "sales.SalesOrder", actions: ["read", "create"], field_levels: [] }],
          limits: [],
        },
      },
    ]);
    expect(await screen.findByText(/the program can't sign in/)).toBeInTheDocument();
  });

  it("does not take over the scopes when only the name changes", async () => {
    const seen = backend([account()]);
    const user = userEvent.setup();
    renderWithProviders(<ServiceAccountsPage />);

    await user.click(await screen.findByRole("button", { name: "Edit Web shop" }));
    await user.type(screen.getByLabelText("Name"), " 2");
    await user.click(screen.getByRole("button", { name: "Save account" }));

    await waitFor(() =>
      expect(seen).toEqual([
        {
          method: "PATCH",
          path: "/account-1",
          body: { version: 3, name: "Web shop 2", description: "" },
        },
      ]),
    );
  });

  it("keeps the dialog open with the reason when saving is refused", async () => {
    backend([account()]);
    server.use(
      http.patch(`${ACCOUNTS}/:id`, () =>
        HttpResponse.json(
          {
            type: "permission_denied",
            title: "Not allowed",
            status: 403,
            detail: "You can only give an account what you may do yourself.",
          },
          { status: 403 },
        ),
      ),
    );
    const user = userEvent.setup();
    renderWithProviders(<ServiceAccountsPage />);

    await user.click(await screen.findByRole("button", { name: "Edit Web shop" }));
    await user.click(screen.getByRole("button", { name: "Save account" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("what you may do yourself");
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });

  it("shows a new secret once", async () => {
    const seen = backend([account({ secrets: [liveSecret("secret-1", "aaaa")] })]);
    const user = userEvent.setup();
    renderWithProviders(<ServiceAccountsPage />);

    await user.click(await screen.findByRole("button", { name: "1 secret" }));
    await user.selectOptions(screen.getByLabelText("The current secret works for"), "7 more days");
    await user.click(screen.getByRole("button", { name: "Issue a secret" }));

    const dialog = await screen.findByRole("dialog", { name: "Copy the secret now" });
    expect(within(dialog).getByLabelText("Client ID")).toHaveValue("account-1");
    expect(within(dialog).getByLabelText("Client secret")).toHaveValue(SECRET);
    expect(seen).toEqual([
      { method: "POST", path: "/account-1/secrets", body: { overlap_hours: 168 } },
    ]);

    const writeText = vi.spyOn(navigator.clipboard, "writeText");
    await user.click(within(dialog).getByRole("button", { name: "Copy: Client secret" }));
    expect(writeText).toHaveBeenCalledWith(SECRET);
    await user.click(within(dialog).getByRole("button", { name: "I have stored it" }));
    expect(screen.queryByDisplayValue(SECRET)).not.toBeInTheDocument();
  });

  it("offers no third secret, and revokes one after asking", async () => {
    const seen = backend([
      account({ secrets: [liveSecret("secret-2", "bbbb"), liveSecret("secret-1", "aaaa")] }),
    ]);
    const user = userEvent.setup();
    renderWithProviders(<ServiceAccountsPage />);

    await user.click(await screen.findByRole("button", { name: "2 secrets" }));
    expect(screen.getByRole("button", { name: "Issue a secret" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Revoke the secret ending in aaaa" }));
    const question = screen.getByRole("alertdialog");
    expect(question).toHaveTextContent("Programs that use it stop at once");
    expect(seen).toEqual([]);
    await user.click(within(question).getByRole("button", { name: "Revoke" }));

    await waitFor(() =>
      expect(seen).toEqual([{ method: "DELETE", path: "/account-1/secrets/secret-1", body: null }]),
    );
  });

  it("disables an account at its version and deletes it after asking", async () => {
    const seen = backend([account()]);
    const user = userEvent.setup();
    renderWithProviders(<ServiceAccountsPage />);

    await user.click(await screen.findByRole("button", { name: "Disable" }));
    await waitFor(() =>
      expect(seen).toEqual([
        { method: "PATCH", path: "/account-1", body: { version: 3, enabled: false } },
      ]),
    );
    await user.click(screen.getByRole("button", { name: "Delete Web shop" }));
    await user.click(
      within(screen.getByRole("alertdialog")).getByRole("button", { name: "Delete account" }),
    );
    await waitFor(() =>
      expect(seen.at(-1)).toEqual({ method: "DELETE", path: "/account-1", body: null }),
    );
  });

  it("limits an account to picked records", async () => {
    const seen = backend([account()]);
    server.use(
      http.get("/api/v1/resource/crm.Customer/search", () =>
        HttpResponse.json({ items: [{ id: "customer-1", name: "Acme" }] }),
      ),
      http.get("/api/v1/resource/crm.Customer", () =>
        HttpResponse.json({ items: [{ id: "customer-1", name: "Acme" }], next_cursor: null }),
      ),
    );
    const user = userEvent.setup();
    renderWithProviders(<ServiceAccountsPage />);

    await user.click(await screen.findByRole("button", { name: "Edit Web shop" }));
    await user.selectOptions(screen.getByLabelText("Limit to records of"), "Customers");
    await user.type(screen.getByLabelText("Record"), "Ac");
    await user.click(await screen.findByRole("button", { name: /Acme/ }));
    await user.click(screen.getByRole("button", { name: "Save account" }));

    await waitFor(() =>
      expect(seen).toMatchObject([
        { body: { limits: [{ entity: "crm.Customer", values: ["customer-1"] }] } },
      ]),
    );
  });

  it.each([
    { answer: () => HttpResponse.json({ items: [], next_cursor: null }), text: "Not available" },
    { answer: () => new HttpResponse(null, { status: 500 }), text: "Could not load" },
  ])("says $text for a limit without a title, never its id", async ({ answer, text }) => {
    backend([account({ limits: [{ entity: "crm.Customer", values: ["customer-1"] }] })]);
    server.use(
      http.get("/api/v1/meta/crm.Customer", () => HttpResponse.json(customerMeta)),
      http.get("/api/v1/resource/crm.Customer", answer),
    );
    const user = userEvent.setup();
    renderWithProviders(<ServiceAccountsPage />);

    await user.click(await screen.findByRole("button", { name: "Edit Web shop" }));
    const remove = await screen.findByRole("button", { name: `Remove ${text}` });
    expect(remove.parentElement).toHaveTextContent(text);
    expect(screen.getByRole("dialog")).not.toHaveTextContent("customer-1");
  });

  it("speaks Hungarian", async () => {
    backend([account()]);
    renderWithProviders(<ServiceAccountsPage />, { language: "hu" });
    const shop = await screen.findByRole("region", { name: "Web shop" });
    await waitFor(() => expect(shop).toHaveTextContent("Sales orders: Olvasás és Létrehozás"));
    expect(screen.getByRole("button", { name: "Új fiók" })).toBeInTheDocument();
  });
});
