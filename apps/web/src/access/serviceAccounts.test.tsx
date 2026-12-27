import type { ServiceAccount, ServiceAccountRecordType } from "@justerp/engine";
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it, vi } from "vitest";
import { customerMeta } from "../test/fixtures.js";
import { server } from "../test/msw/server.js";
import { renderWithProviders, testQueryClient } from "../test/render.js";
import { ServiceAccountsPage } from "./ServiceAccountsPage.js";

const ACCOUNTS = "/api/v1/access/service-accounts";
const SECRET = "jerp_sa_shown-only-once";

const RECORD_TYPES: ServiceAccountRecordType[] = [
  {
    entity: "sales.SalesOrder",
    module: "sales",
    module_label: "Sales",
    label: "Sales orders",
    actions: ["read", "create", "write", "submit", "cancel", "amend"],
    field_levels: [1],
    links: ["crm.Customer"],
  },
  {
    entity: "crm.Customer",
    module: "crm",
    module_label: "CRM",
    label: "Customers",
    actions: ["read", "create"],
    field_levels: [],
    links: [],
  },
  {
    entity: "inventory.Item",
    module: "inventory",
    module_label: "Inventory",
    label: "Items",
    actions: ["read"],
    field_levels: [],
    links: [],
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
    granted_by_left: false,
    not_in_effect: {},
    secrets: [],
    created_at: "2026-03-01T08:00:00Z",
    version: 3,
    ...values,
  };
}

function liveSecret(
  id: string,
  hint: string,
  values: Partial<ServiceAccount["secrets"][number]> = {},
): ServiceAccount["secrets"][number] {
  return {
    id,
    hint,
    created_at: "2026-03-01T08:00:00Z",
    created_by: "user-1",
    created_by_name: "Ada Admin",
    created_by_left: false,
    not_in_effect: {},
    expires_at: null,
    last_used_at: null,
    ...values,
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

/** The server says no to one kind of write. */
function refuse(method: "patch" | "delete" | "post", path: string, detail: string): void {
  server.use(
    http[method](`${ACCOUNTS}${path}`, () =>
      HttpResponse.json(
        { type: "conflict", title: "Conflict", status: 409, detail },
        { status: 409 },
      ),
    ),
  );
}

/** Customers that can be found and have titles. */
function customers(...items: { id: string; name: string; customer_name: string }[]): void {
  server.use(
    http.get("/api/v1/meta/crm.Customer", () => HttpResponse.json(customerMeta)),
    http.get("/api/v1/resource/crm.Customer/search", () => HttpResponse.json({ items })),
    http.get("/api/v1/resource/crm.Customer", () =>
      HttpResponse.json({ items, next_cursor: null }),
    ),
  );
}

const ACME = { id: "customer-1", name: "CUST-1", customer_name: "Acme" };
const BLUE = { id: "customer-2", name: "CUST-2", customer_name: "Blue Bakery" };

describe("ServiceAccountsPage", () => {
  it("says what an account may do, and what is not in effect", async () => {
    customers(ACME);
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
    await waitFor(() => expect(shop).toHaveTextContent("Limited to Customers: Acme"));
    expect(shop).toHaveTextContent("Ada Admin answers for this account and may not do it");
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
    const types = within(dialog).getByLabelText("Add a record type");
    // The arrow keys walk through a select: a choice alone gives no right yet.
    await user.selectOptions(types, "Customers");
    await user.selectOptions(types, "Sales orders");
    expect(within(dialog).queryByRole("group", { name: "Customers" })).not.toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "Add" }));
    expect(within(types).queryByText("Sales orders")).not.toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Add" })).toBeDisabled();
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
    expect(within(dialog).getByText("Copied.")).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "I have stored it" }));
    expect(screen.queryByDisplayValue(SECRET)).not.toBeInTheDocument();
  });

  it("keeps the secret until it is said to be stored", async () => {
    backend([account()]);
    const user = userEvent.setup();
    const queryClient = testQueryClient();
    renderWithProviders(<ServiceAccountsPage />, { queryClient });
    const held = () =>
      JSON.stringify(
        queryClient
          .getMutationCache()
          .getAll()
          .map((m) => m.state),
      );

    await user.click(await screen.findByRole("button", { name: "0 secrets" }));
    await user.click(screen.getByRole("button", { name: "Issue a secret" }));
    const secret = await screen.findByDisplayValue(SECRET);
    expect(held()).toContain(SECRET);

    await user.keyboard("{Escape}");
    fireEvent.pointerDown(document.body);
    await user.click(document.querySelector(".bg-overlay") ?? document.body);
    expect(secret).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Close" })).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "I have stored it" }));
    expect(screen.queryByDisplayValue(SECRET)).not.toBeInTheDocument();
    await waitFor(() => expect(held()).not.toContain(SECRET));
  });

  it("forgets the secret when the page is left with it open", async () => {
    backend([account()]);
    const user = userEvent.setup();
    const queryClient = testQueryClient();
    const { unmount } = renderWithProviders(<ServiceAccountsPage />, { queryClient });
    await user.click(await screen.findByRole("button", { name: "0 secrets" }));
    await user.click(screen.getByRole("button", { name: "Issue a secret" }));
    await screen.findByDisplayValue(SECRET);

    unmount();
    await waitFor(() => expect(queryClient.getMutationCache().getAll()).toEqual([]));
  });

  it("says when the secret could not be copied", async () => {
    backend([account()]);
    const user = userEvent.setup();
    renderWithProviders(<ServiceAccountsPage />);
    await user.click(await screen.findByRole("button", { name: "0 secrets" }));
    await user.click(screen.getByRole("button", { name: "Issue a secret" }));

    vi.spyOn(navigator.clipboard, "writeText").mockRejectedValue(new Error("not allowed"));
    await user.click(await screen.findByRole("button", { name: "Copy: Client secret" }));
    expect(await screen.findByText(/Could not copy/)).toBeInTheDocument();
    expect(screen.queryByText("Copied.")).not.toBeInTheDocument();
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

  it("says why a secret was not revoked, and reads the list again", async () => {
    const accounts = [account({ secrets: [liveSecret("secret-1", "aaaa")] })];
    backend(accounts);
    refuse("delete", "/:id/secrets/:secret", "This secret has ended already.");
    const user = userEvent.setup();
    renderWithProviders(<ServiceAccountsPage />);

    await user.click(await screen.findByRole("button", { name: "1 secret" }));
    await user.click(screen.getByRole("button", { name: "Revoke the secret ending in aaaa" }));
    accounts[0] = account({ secrets: [] });
    await user.click(
      within(screen.getByRole("alertdialog")).getByRole("button", { name: "Revoke" }),
    );

    expect(await screen.findByRole("alert")).toHaveTextContent("ended already");
    await waitFor(() => expect(screen.queryByText("…aaaa")).not.toBeInTheDocument());
  });

  it("says why an account was not disabled", async () => {
    backend([account()]);
    refuse("patch", "/:id", "Changed by somebody else.");
    const user = userEvent.setup();
    renderWithProviders(<ServiceAccountsPage />);
    await user.click(await screen.findByRole("button", { name: "Disable" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Changed by somebody else.");
  });

  it("says why an account was not deleted", async () => {
    backend([account()]);
    refuse("delete", "/:id", "Sign-in is not available.");
    const user = userEvent.setup();
    renderWithProviders(<ServiceAccountsPage />);
    await user.click(await screen.findByRole("button", { name: "Delete Web shop" }));
    await user.click(screen.getByRole("button", { name: "Delete account" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Sign-in is not available.");
  });

  it("takes over an account whose person has left", async () => {
    const nothing = { "sales.SalesOrder": ["read", "create"] };
    const left = { granted_by_left: true, not_in_effect: nothing };
    const old = liveSecret("secret-1", "aaaa", { created_by_left: true, not_in_effect: nothing });
    const accounts = [account({ ...left, secrets: [old] })];
    const seen = backend(accounts);
    const user = userEvent.setup();
    renderWithProviders(<ServiceAccountsPage />);

    const shop = await screen.findByRole("region", { name: "Web shop" });
    expect(shop).toHaveTextContent("Ada Admin answered for this account and has left");
    expect(shop).toHaveTextContent("One secret does not work fully");
    await user.click(within(shop).getByRole("button", { name: "Take over Web shop" }));
    const question = screen.getByRole("alertdialog", { name: "Take over Web shop?" });
    expect(question).toHaveTextContent("You answer for the account from then on");
    expect(question).toHaveTextContent("then revoke the old one");
    expect(seen).toEqual([]);

    accounts[0] = account({ granted_by_name: "Bea Boss", secrets: [old], version: 4 });
    await user.click(within(question).getByRole("button", { name: "Take over" }));
    // Always with the scopes: they are what makes the caller answer for it.
    await waitFor(() =>
      expect(seen).toEqual([
        {
          method: "PATCH",
          path: "/account-1",
          body: {
            version: 3,
            scopes: [{ entity: "sales.SalesOrder", actions: ["read", "create"], field_levels: [] }],
          },
        },
      ]),
    );
    await waitFor(() => expect(shop).toHaveTextContent("Bea Boss answers for this account."));
    expect(within(shop).queryByRole("button", { name: /Take over/ })).not.toBeInTheDocument();

    // The secrets are open now, and say what is left to do.
    expect(within(shop).getByText("…aaaa").closest("li")).toHaveTextContent(
      "Issue a new secret, put it into the program, then revoke this one.",
    );
    accounts[0] = account({ granted_by_name: "Bea Boss", secrets: [liveSecret("new", "cccc")] });
    await user.click(screen.getByRole("button", { name: "Revoke the secret ending in aaaa" }));
    await user.click(
      within(screen.getByRole("alertdialog")).getByRole("button", { name: "Revoke" }),
    );
    await waitFor(() => expect(shop).not.toHaveTextContent("has left"));
  });

  it("says why an account could not be taken over", async () => {
    backend([account({ not_in_effect: { "sales.SalesOrder": ["create"] } })]);
    refuse("patch", "/:id", "You can only give an account what you may do yourself.");
    const user = userEvent.setup();
    renderWithProviders(<ServiceAccountsPage />);
    await user.click(await screen.findByRole("button", { name: "Take over Web shop" }));
    const question = screen.getByRole("alertdialog");
    expect(question).not.toHaveTextContent("revoke the old one");
    await user.click(within(question).getByRole("button", { name: "Take over" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("what you may do yourself");
  });

  it.each([
    { others: [], text: "Issue a new secret, put it into the program, then revoke this one." },
    {
      others: [liveSecret("secret-2", "bbbb")],
      text: "Make sure the program uses the other secret, then revoke this one.",
    },
    {
      others: [
        liveSecret("secret-2", "bbbb", { not_in_effect: { "sales.SalesOrder": ["create"] } }),
      ],
      text: "Revoke this secret, then issue a new one and put it into the program.",
    },
  ])("says what to do with a secret of somebody who left: $text", async ({ others, text }) => {
    const nothing = { "sales.SalesOrder": ["read", "create"] };
    const old = liveSecret("secret-1", "aaaa", { created_by_left: true, not_in_effect: nothing });
    backend([account({ secrets: [...others, old] })]);
    const user = userEvent.setup();
    renderWithProviders(<ServiceAccountsPage />);
    await user.click(await screen.findByRole("button", { name: /^\d secrets?$/ }));
    const item = screen.getByText("…aaaa").closest("li");
    expect(item).toHaveTextContent("Ada Admin issued this secret and has left");
    expect(item).toHaveTextContent("by Ada Admin (has left)");
    expect(item).toHaveTextContent(text);
  });

  it("keeps rights on the screen that the caller can't give", async () => {
    backend([
      account({
        scopes: [
          { entity: "sales.SalesOrder", actions: ["read", "export"], field_levels: [2] },
          { entity: "hr.Payslip", actions: ["read", "delete"], field_levels: [] },
        ],
      }),
    ]);
    const user = userEvent.setup();
    renderWithProviders(<ServiceAccountsPage />);
    await user.click(await screen.findByRole("button", { name: "Edit Web shop" }));
    const orders = screen.getByRole("group", { name: "Sales orders" });
    expect(within(orders).getByLabelText("Export")).toBeChecked();
    expect(within(orders).getByLabelText("Fields of level 2")).toBeChecked();
    const unknown = screen.getByRole("group", { name: "hr.Payslip" });
    expect(within(unknown).getByLabelText("Delete")).toBeChecked();
  });

  it("keeps the first record of a limit when a second is picked", async () => {
    const seen = backend([
      account({ limits: [{ entity: "crm.Customer", values: ["customer-1"] }] }),
    ]);
    customers(ACME, BLUE);
    const user = userEvent.setup();
    renderWithProviders(<ServiceAccountsPage />);
    await user.click(await screen.findByRole("button", { name: "Edit Web shop" }));
    await user.selectOptions(screen.getByLabelText("Limit to records of"), "Customers");
    await user.type(screen.getByLabelText("Record"), "CUST");
    await user.click(await screen.findByRole("button", { name: /CUST-2/ }));
    await user.click(screen.getByRole("button", { name: "Save account" }));
    await waitFor(() =>
      expect(seen).toMatchObject([
        { body: { limits: [{ entity: "crm.Customer", values: ["customer-1", "customer-2"] }] } },
      ]),
    );
  });

  it("names the chosen record types that a limit leaves open", async () => {
    backend([
      account({
        scopes: ["sales.SalesOrder", "crm.Customer", "inventory.Item"].map((entity) => ({
          entity,
          actions: ["read"],
          field_levels: [],
        })),
        limits: [{ entity: "crm.Customer", values: ["customer-1"] }],
      }),
    ]);
    customers(ACME);
    const user = userEvent.setup();
    renderWithProviders(<ServiceAccountsPage />);
    await user.click(await screen.findByRole("button", { name: "Edit Web shop" }));
    const open = "The limit to Customers does not narrow Items: the account sees all";
    expect(screen.getByText(new RegExp(open))).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Remove Items" }));
    expect(screen.queryByText(/does not narrow/)).not.toBeInTheDocument();
  });

  it("saves no account without the limit that was typed for it", async () => {
    const seen = backend([account()]);
    customers(ACME, BLUE);
    const user = userEvent.setup();
    renderWithProviders(<ServiceAccountsPage />);
    await user.click(await screen.findByRole("button", { name: "Edit Web shop" }));
    const save = screen.getByRole("button", { name: "Save account" });

    // A type without a record is no limit.
    await user.selectOptions(screen.getByLabelText("Limit to records of"), "Customers");
    await user.click(save);
    const search = screen.getByLabelText("Record");
    expect(search).toHaveFocus();
    expect(search).toHaveAccessibleDescription(/No record is picked for Customers/);

    // Text in the search is none either, by keyboard or with the mouse.
    await user.type(search, "CUST");
    expect(search).toHaveAccessibleDescription("");
    await screen.findByRole("button", { name: /CUST-2/ });
    await user.keyboard("{Enter}");
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    await user.click(save);
    expect(search).toHaveAccessibleDescription(/not picked yet/);
    expect(seen).toEqual([]);

    // Also once a first record is picked and a second one is only typed.
    await user.click(screen.getByRole("button", { name: /CUST-1/ }));
    expect(search).toHaveFocus();
    await user.type(search, "CUST-2");
    await user.click(save);
    expect(search).toHaveAccessibleDescription(/not picked yet/);
    expect(seen).toEqual([]);
    await user.clear(search);
    await user.click(save);
    await waitFor(() =>
      expect(seen).toMatchObject([
        { body: { limits: [{ entity: "crm.Customer", values: ["customer-1"] }] } },
      ]),
    );
  });

  it("picks the only result with Enter, and never submits the form", async () => {
    const seen = backend([account()]);
    customers(ACME);
    const user = userEvent.setup();
    renderWithProviders(<ServiceAccountsPage />);
    await user.click(await screen.findByRole("button", { name: "Edit Web shop" }));
    await user.selectOptions(screen.getByLabelText("Limit to records of"), "Customers");
    const search = screen.getByLabelText("Record");
    await user.type(search, "acme");
    await screen.findByRole("button", { name: /CUST-1/ });

    await user.keyboard("{Enter}");
    expect(await screen.findByRole("button", { name: "Remove Acme" })).toBeInTheDocument();
    expect(search).toHaveFocus();
    expect(search).toHaveValue("");
    await user.keyboard("{Enter}");
    expect(seen).toEqual([]);
  });

  it("takes no record of an earlier search", async () => {
    backend([account()]);
    const held: Record<string, () => void> = {};
    server.use(
      http.get("/api/v1/meta/crm.Customer", () => HttpResponse.json(customerMeta)),
      http.get("/api/v1/resource/crm.Customer/search", async ({ request }) => {
        const query = new URL(request.url).searchParams.get("q") ?? "";
        const { id, name } = query === "ba" ? BLUE : ACME;
        if (query !== "b") await new Promise<void>((resolve) => (held[query] = resolve));
        return HttpResponse.json({ items: [{ id, name }] });
      }),
    );
    const user = userEvent.setup();
    renderWithProviders(<ServiceAccountsPage />);
    await user.click(await screen.findByRole("button", { name: "Edit Web shop" }));
    await user.selectOptions(screen.getByLabelText("Limit to records of"), "Customers");
    const search = screen.getByLabelText("Record");
    await user.type(search, "b");
    await screen.findByRole("button", { name: /CUST-1/ });

    // The only result on the screen belongs to "b", not to what is typed now.
    await user.type(search, "a");
    await waitFor(() => expect(held.ba).toBeDefined());
    await user.keyboard("{Enter}");
    expect(search).toHaveValue("ba");

    // An answer that arrives after a later one is thrown away.
    await user.type(search, "k");
    await waitFor(() => expect(held.bak).toBeDefined());
    // Giving up the earlier one is no failure, and the search still runs.
    expect(screen.getByText("Searching…")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    held.bak?.();
    await waitFor(() => expect(screen.queryByText("Searching…")).not.toBeInTheDocument());
    held.ba?.();
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(screen.getByRole("button", { name: /CUST-1/ })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /CUST-2/ })).not.toBeInTheDocument();
  });

  it("saves no account without the record type that was chosen for it", async () => {
    const seen = backend([account()]);
    const user = userEvent.setup();
    renderWithProviders(<ServiceAccountsPage />);
    await user.click(await screen.findByRole("button", { name: "Edit Web shop" }));
    const types = screen.getByLabelText("Add a record type");
    await user.selectOptions(types, "Items");
    await user.click(screen.getByRole("button", { name: "Save account" }));
    expect(types).toHaveFocus();
    expect(types).toHaveAccessibleDescription(/Items is not added yet/);
    expect(seen).toEqual([]);

    await user.click(screen.getByRole("button", { name: "Add" }));
    expect(types).toHaveFocus();
    expect(types).toHaveAccessibleDescription("");
    await user.click(screen.getByRole("button", { name: "Save account" }));
    await waitFor(() => expect(seen).toHaveLength(1));
  });

  it("sorts the record types as the reader's language does", async () => {
    backend([account({ scopes: [] })]);
    const labels = {
      "sales.SalesOrder": "Zár",
      "crm.Customer": "Cukor",
      "inventory.Item": "Csiga",
    };
    server.use(
      http.get(`${ACCOUNTS}/record-types`, () =>
        HttpResponse.json({
          items: [
            ...Object.entries(labels),
            ["core.Unit", "Áru"] as const,
            ["core.Term", "Cipő"] as const,
          ].map(([entity, label]) => ({ ...RECORD_TYPES[1], entity, label })),
        }),
      ),
    );
    const user = userEvent.setup();
    renderWithProviders(<ServiceAccountsPage />, { language: "hu" });
    await user.click(await screen.findByRole("button", { name: "Web shop szerkesztése" }));
    for (const id of ["scope-add", "limit-entity"]) {
      const options = document.querySelectorAll(`#${id} option`);
      const shown = [...options].slice(1).map((option) => option.textContent);
      // `cs` is a letter of its own after `c` in Hungarian.
      expect(shown).toEqual(["Áru", "Cipő", "Cukor", "Csiga", "Zár"]);
    }
  });

  it("puts the record types under the names of their modules, sorted as well", async () => {
    backend([account({ scopes: [] })]);
    const types = [
      ["Zár", "Csiga"],
      ["Értékesítés", "Rendelés"],
      ["Áruház", "Zokni"],
      ["Áruház", "Áru"],
    ];
    server.use(
      http.get(`${ACCOUNTS}/record-types`, () =>
        HttpResponse.json({
          items: types.map(([module_label, label]) => ({
            ...RECORD_TYPES[1],
            entity: `any.${label}`,
            module_label,
            label,
          })),
        }),
      ),
    );
    const user = userEvent.setup();
    renderWithProviders(<ServiceAccountsPage />, { language: "hu" });
    await user.click(await screen.findByRole("button", { name: "Web shop szerkesztése" }));
    for (const id of ["scope-add", "limit-entity"]) {
      const groups = [...document.querySelectorAll<HTMLOptGroupElement>(`#${id} optgroup`)];
      expect(
        groups.map((group) => [
          group.label,
          ...[...group.querySelectorAll("option")].map((option) => option.textContent),
        ]),
      ).toEqual([
        ["Áruház", "Áru", "Zokni"],
        ["Értékesítés", "Rendelés"],
        ["Zár", "Csiga"],
      ]);
    }
  });

  it("says which record types it can't judge, once there is a limit", async () => {
    backend([
      account({
        scopes: ["sales.SalesOrder", "hr.Payslip"].map((entity) => ({
          entity,
          actions: ["read"],
          field_levels: [],
        })),
      }),
    ]);
    customers(ACME);
    const user = userEvent.setup();
    renderWithProviders(<ServiceAccountsPage />);
    await user.click(await screen.findByRole("button", { name: "Edit Web shop" }));
    expect(screen.queryByText(/can't be checked here/)).not.toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("Limit to records of"), "Customers");
    await user.type(screen.getByLabelText("Record"), "Ac");
    await user.click(await screen.findByRole("button", { name: /Acme/ }));
    expect(screen.getByText(/can't be checked here/)).toHaveTextContent(
      "The limits may not narrow hr.Payslip either. This can't be checked here, because you have no rights to this record type.",
    );
    await user.click(screen.getByRole("button", { name: "Remove hr.Payslip" }));
    expect(screen.queryByText(/can't be checked here/)).not.toBeInTheDocument();
  });

  it("offers records by their title, with the number beside it", async () => {
    backend([account()]);
    const twin = { ...BLUE, customer_name: "Acme" };
    // The server leaves out what the reader may not see: here the name of the third.
    const nameless = { id: "customer-3", name: "CUST-3" };
    customers(ACME, twin, nameless as typeof ACME);
    const user = userEvent.setup();
    renderWithProviders(<ServiceAccountsPage />);
    await user.click(await screen.findByRole("button", { name: "Edit Web shop" }));
    await user.selectOptions(screen.getByLabelText("Limit to records of"), "Customers");
    await user.type(screen.getByLabelText("Record"), "Ac");
    const found = await screen.findByRole("list", { name: "Record options" });
    expect(
      within(found)
        .getAllByRole("button")
        .map((button) => button.getAttribute("aria-label")),
    ).toEqual(["Pick record Acme (CUST-1)", "Pick record Acme (CUST-2)", "Pick record CUST-3"]);
    expect(within(found).getByRole("button", { name: /CUST-2/ })).toHaveTextContent("AcmeCUST-2");

    await user.click(within(found).getByRole("button", { name: /CUST-2/ }));
    expect(screen.getByRole("dialog")).not.toHaveTextContent("customer-");
  });

  it("stops saying that it searches once a record is picked", async () => {
    backend([account()]);
    customers(ACME);
    server.use(
      http.get("/api/v1/resource/crm.Customer/search", async ({ request }) => {
        const query = new URL(request.url).searchParams.get("q");
        if (query !== "a") await new Promise(() => undefined);
        return HttpResponse.json({ items: [ACME] });
      }),
    );
    const user = userEvent.setup();
    renderWithProviders(<ServiceAccountsPage />);
    await user.click(await screen.findByRole("button", { name: "Edit Web shop" }));
    await user.selectOptions(screen.getByLabelText("Limit to records of"), "Customers");
    await user.type(screen.getByLabelText("Record"), "a");
    const result = await screen.findByRole("button", { name: /Acme/ });
    await user.type(screen.getByLabelText("Record"), "c");
    expect(screen.getByText("Searching…")).toBeInTheDocument();
    await user.click(result);
    expect(screen.queryByText("Searching…")).not.toBeInTheDocument();
  });

  describe("gives the focus back", () => {
    it.each(["New account", "Edit Web shop", "Delete Web shop", "Take over Web shop"])(
      "to “%s” when its dialog is left",
      async (name) => {
        backend([account({ not_in_effect: { "sales.SalesOrder": ["create"] } })]);
        const user = userEvent.setup();
        renderWithProviders(<ServiceAccountsPage />);
        const button = await screen.findByRole("button", { name });
        button.focus();
        await user.keyboard("{Enter}");
        expect(button).not.toHaveFocus();
        await user.keyboard("{Escape}");
        await waitFor(() => expect(button).toHaveFocus());
      },
    );

    it("to the button that issued the secret, or the list when no more fit", async () => {
      const accounts = [account()];
      backend(accounts);
      const user = userEvent.setup();
      renderWithProviders(<ServiceAccountsPage />);
      await user.click(await screen.findByRole("button", { name: "0 secrets" }));
      const issue = screen.getByRole("button", { name: "Issue a secret" });
      await user.click(issue);
      await user.click(await screen.findByRole("button", { name: "I have stored it" }));
      await waitFor(() => expect(issue).toHaveFocus());

      accounts[0] = account({ secrets: [liveSecret("a", "aaaa"), liveSecret("b", "bbbb")] });
      await user.click(issue);
      await user.click(await screen.findByRole("button", { name: "I have stored it" }));
      expect(issue).toBeDisabled();
      await waitFor(() => expect(screen.getByRole("button", { name: "2 secrets" })).toHaveFocus());
    });

    it("to the list of secrets when one is revoked", async () => {
      const accounts = [account({ secrets: [liveSecret("secret-1", "aaaa")] })];
      backend(accounts);
      const user = userEvent.setup();
      renderWithProviders(<ServiceAccountsPage />);
      await user.click(await screen.findByRole("button", { name: "1 secret" }));
      await user.click(screen.getByRole("button", { name: "Revoke the secret ending in aaaa" }));
      accounts[0] = account();
      await user.click(screen.getByRole("button", { name: "Revoke" }));
      await waitFor(() => expect(screen.getByRole("button", { name: "0 secrets" })).toHaveFocus());
    });

    it("to the account when it is taken over", async () => {
      const accounts = [account({ not_in_effect: { "sales.SalesOrder": ["create"] } })];
      backend(accounts);
      const user = userEvent.setup();
      renderWithProviders(<ServiceAccountsPage />);
      await user.click(await screen.findByRole("button", { name: "Take over Web shop" }));
      accounts[0] = account();
      await user.click(screen.getByRole("button", { name: "Take over" }));
      await waitFor(() => expect(screen.getByRole("button", { name: "0 secrets" })).toHaveFocus());
    });

    it("to “New account” when an account is deleted", async () => {
      const accounts = [account()];
      backend(accounts);
      const user = userEvent.setup();
      renderWithProviders(<ServiceAccountsPage />);
      await user.click(await screen.findByRole("button", { name: "Delete Web shop" }));
      accounts.length = 0;
      await user.click(screen.getByRole("button", { name: "Delete account" }));
      await waitFor(() =>
        expect(screen.getByRole("button", { name: "New account" })).toHaveFocus(),
      );
    });
  });

  it("says when no record is found", async () => {
    backend([account()]);
    customers();
    const user = userEvent.setup();
    renderWithProviders(<ServiceAccountsPage />);
    await user.click(await screen.findByRole("button", { name: "Edit Web shop" }));
    await user.selectOptions(screen.getByLabelText("Limit to records of"), "Customers");
    await user.type(screen.getByLabelText("Record"), "x");
    expect(await screen.findByText("No records found.")).toBeInTheDocument();
  });

  it("limits an account to picked records", async () => {
    const seen = backend([account()]);
    customers(ACME);
    const user = userEvent.setup();
    renderWithProviders(<ServiceAccountsPage />);

    await user.click(await screen.findByRole("button", { name: "Edit Web shop" }));
    await user.selectOptions(screen.getByLabelText("Limit to records of"), "Customers");
    await user.type(screen.getByLabelText("Record"), "Ac");
    await user.click(await screen.findByRole("button", { name: /CUST-1/ }));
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
