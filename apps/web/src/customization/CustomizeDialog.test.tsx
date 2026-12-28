import {
  useSessionStore,
  useUiStore,
  type CustomField,
  type CustomFieldValues,
} from "@justerp/engine";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { delay, http, HttpResponse } from "msw";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { noContent } from "../test/msw/noContent.js";
import { server } from "../test/msw/server.js";
import { renderWithProviders } from "../test/render.js";
import { CustomFieldForm } from "./CustomFieldForm.js";
import { CustomizeButton, CustomizeDialog } from "./CustomizeDialog.js";

const ENTITY = "test.Customer";

afterEach(() => {
  vi.useRealTimers();
});

const tierField: CustomField = {
  name: "loyalty_tier",
  type: "select",
  label: "Loyalty tier",
  options: ["Bronze", "Silver", "Gold"],
  required: false,
  in_list_view: true,
  in_filter: true,
  help_text: null,
  personal_data: false,
};

/**
 * Stateful stub for the custom-field endpoints. `posted` and `deleted`
 * record writes; `fields` is the list GET returns (POST appends to it so
 * the list tab reflects the creation after the mutation invalidates).
 */
function useFieldBackend(
  initial: CustomField[] = [],
  values: CustomFieldValues = {
    records: 0,
    deleted_type: null,
    clearing: false,
    personal_data: false,
  },
) {
  let fields = [...initial];
  let stored = values;
  const cleared: unknown[] = [];
  const posted: unknown[] = [];
  const patched: unknown[] = [];
  const deleted: string[] = [];
  server.resetHandlers();
  server.use(
    http.get("/api/v1/meta/:entity/custom-fields", () => HttpResponse.json(fields)),
    http.get("/api/v1/meta/:entity/custom-fields/:name/values", () => HttpResponse.json(stored)),
    http.post(
      "/api/v1/meta/:entity/custom-fields/:name/clear-values",
      async ({ params, request }) => {
        cleared.push({ name: params.name, body: await request.json() });
        stored = { records: 0, deleted_type: null, clearing: false, personal_data: false };
        return HttpResponse.json(stored);
      },
    ),
    http.post("/api/v1/meta/:entity/custom-fields", async ({ request }) => {
      const body = (await request.json()) as CustomField;
      posted.push(body);
      fields = [...fields, tierField];
      return HttpResponse.json(tierField, { status: 201 });
    }),
    http.patch("/api/v1/meta/:entity/custom-fields/:name", async ({ params, request }) => {
      patched.push({ name: params.name, body: await request.json() });
      return HttpResponse.json(tierField);
    }),
    http.delete("/api/v1/meta/:entity/custom-fields/:name", ({ params }) => {
      deleted.push(params.name as string);
      fields = fields.filter((field) => field.name !== params.name);
      return noContent();
    }),
  );
  return { posted, patched, deleted, cleared };
}

/** renderWithProviders seeds a role-less session; grant admin after render. */
function asAdmin(): void {
  useSessionStore.getState().setSession({
    tenantId: "tenant-1",
    userId: "user-1",
    email: "admin@example.com",
    accessToken: "token",
    roles: ["Tenant Admin"],
  });
}

beforeEach(() => {
  useUiStore.getState().clearToasts();
});

function renderDialog(): void {
  renderWithProviders(
    <CustomizeDialog entity={ENTITY} entityLabel="Customer" open onOpenChange={() => undefined} />,
  );
}

describe("CustomizeButton", () => {
  it("stays hidden for non-admins", () => {
    renderWithProviders(<CustomizeButton entity={ENTITY} entityLabel="Customer" />);
    expect(screen.queryByRole("button", { name: "Customize" })).not.toBeInTheDocument();
  });

  it("opens the dialog for Tenant Admins", async () => {
    const user = userEvent.setup();
    useFieldBackend();
    renderWithProviders(<CustomizeButton entity={ENTITY} entityLabel="Customer" />);
    asAdmin();
    await user.click(await screen.findByRole("button", { name: "Customize" }));
    expect(await screen.findByRole("dialog", { name: "Customize Customer" })).toBeVisible();
  });
});

describe("CustomizeDialog", () => {
  it("lists the entity's custom fields", async () => {
    const user = userEvent.setup();
    useFieldBackend([tierField]);
    renderWithProviders(
      <CustomizeDialog
        entity={ENTITY}
        entityLabel="Customer"
        open
        onOpenChange={() => undefined}
      />,
    );
    await user.click(screen.getByRole("tab", { name: /Fields/ }));
    expect(await screen.findByText("loyalty_tier · select")).toBeVisible();
  });

  it("creates a field and shows a toast", async () => {
    const user = userEvent.setup();
    const { posted } = useFieldBackend();
    renderWithProviders(
      <CustomizeDialog
        entity={ENTITY}
        entityLabel="Customer"
        open
        onOpenChange={() => undefined}
      />,
    );

    await user.type(screen.getByLabelText("Label"), "Loyalty tier");
    expect(screen.getByLabelText("Field name")).toHaveValue("loyalty_tier");
    // shadcn Select is a button + listbox, not a native select.
    await user.click(screen.getByRole("combobox", { name: "Type" }));
    await user.click(await screen.findByRole("option", { name: "select" }));
    await user.type(screen.getByLabelText("Options (one per line)"), "Bronze\nSilver\nGold");
    await user.click(screen.getByRole("switch", { name: "Contains personal data" }));
    await user.click(screen.getByRole("button", { name: "Add field" }));

    await waitFor(() => expect(posted).toHaveLength(1));
    expect(posted[0]).toMatchObject({
      personal_data: true,
      name: "loyalty_tier",
      type: "select",
      label: "Loyalty tier",
      options: ["Bronze", "Silver", "Gold"],
    });
    await waitFor(() =>
      expect(
        useUiStore.getState().toasts.some((t) => t.title === "Field “Loyalty tier” added."),
      ).toBe(true),
    );
    expect(await screen.findByRole("tab", { name: /Fields \(1\)/ })).toBeVisible();
  });

  it("keeps a typed field name, and follows the label again once it is emptied", async () => {
    const user = userEvent.setup();
    const { posted } = useFieldBackend();
    renderWithProviders(
      <CustomizeDialog
        entity={ENTITY}
        entityLabel="Customer"
        open
        onOpenChange={() => undefined}
      />,
    );
    const label = screen.getByLabelText("Label");
    const name = screen.getByLabelText("Field name");

    await user.type(label, "Súly");
    expect(name).toHaveValue("s_ly");
    await user.clear(name);
    expect(name).toHaveValue("");
    await user.type(label, "a");
    expect(name).toHaveValue("s_lya");

    await user.clear(name);
    await user.type(name, "weight");
    expect(name).toHaveValue("weight");
    await user.type(label, " (kg)");
    expect(name).toHaveValue("weight");
    await user.click(screen.getByRole("button", { name: "Add field" }));
    await waitFor(() => expect(posted).toHaveLength(1));
    expect(posted[0]).toMatchObject({ name: "weight", label: "Súlya (kg)" });
  });

  it("maps duplicate-name errors onto the name control", async () => {
    const user = userEvent.setup();
    server.resetHandlers();
    server.use(
      http.get("/api/v1/meta/:entity/custom-fields", () => HttpResponse.json([])),
      http.get("/api/v1/meta/:entity/custom-fields/:name/values", () =>
        HttpResponse.json({
          records: 0,
          deleted_type: null,
          clearing: false,
          personal_data: false,
        }),
      ),
      http.post("/api/v1/meta/:entity/custom-fields", () =>
        HttpResponse.json(
          { errors: [{ field: "name", message: "Field already exists" }] },
          { status: 400 },
        ),
      ),
    );
    renderWithProviders(
      <CustomizeDialog
        entity={ENTITY}
        entityLabel="Customer"
        open
        onOpenChange={() => undefined}
      />,
    );

    await user.type(screen.getByLabelText("Label"), "Loyalty tier");
    await user.click(screen.getByRole("button", { name: "Add field" }));
    expect(await screen.findByText("Field already exists")).toBeVisible();
    // Inline form errors are not toasts.
    expect(useUiStore.getState().toasts).toHaveLength(0);
  });

  it("deactivates a field after confirmation", async () => {
    const user = userEvent.setup();
    const { deleted } = useFieldBackend([tierField]);
    renderWithProviders(
      <CustomizeDialog
        entity={ENTITY}
        entityLabel="Customer"
        open
        onOpenChange={() => undefined}
      />,
    );
    await user.click(screen.getByRole("tab", { name: /Fields/ }));
    await user.click(await screen.findByRole("button", { name: "Deactivate loyalty_tier" }));
    await user.click(screen.getByRole("button", { name: "Deactivate" }));
    await waitFor(() => expect(deleted).toEqual(["loyalty_tier"]));
  });

  it("tells how many records keep a value before it deactivates", async () => {
    const user = userEvent.setup();
    useFieldBackend([tierField], {
      records: 3,
      deleted_type: null,
      clearing: false,
      personal_data: false,
    });
    renderDialog();
    await user.click(screen.getByRole("tab", { name: /Fields/ }));
    await user.click(await screen.findByRole("button", { name: "Deactivate loyalty_tier" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(await within(dialog).findByText("3 records have a value in this field.")).toBeVisible();
    expect(within(dialog).getByText(/same name and type to get them back/)).toBeVisible();
  });
});

describe("editing a field", () => {
  /** What a configuration file can set and this form does not offer. */
  const fromFile: CustomField = {
    ...tierField,
    name: "Tier",
    type: "multi_select",
    label: "Tier ".repeat(30).trim(),
    in_list_view: false,
    in_filter: true,
    help_text: "Pick one. ".repeat(60).trim(),
    personal_data: true,
  };

  async function open(field: CustomField, patched: unknown[]) {
    const user = userEvent.setup();
    renderDialog();
    await user.click(screen.getByRole("tab", { name: /Fields/ }));
    await user.click(await screen.findByRole("button", { name: `Edit ${field.name}` }));
    const save = async () => {
      await user.click(screen.getByRole("button", { name: "Save changes" }));
      await waitFor(() => expect(patched).toHaveLength(1));
      return patched[0];
    };
    return { user, save };
  }

  it("says where the help text appears, also once one is typed", async () => {
    const { patched } = useFieldBackend([fromFile]);
    await open(fromFile, patched);

    expect(screen.getByRole("textbox", { name: /^Help text/ })).toHaveAccessibleDescription(
      "Shown under the field on the form.",
    );
  });

  it("shows whether it holds personal data, and what that means", async () => {
    const { patched } = useFieldBackend([tierField]);
    const { user, save } = await open(tierField, patched);
    const box = screen.getByRole("switch", { name: "Contains personal data" });
    expect(box).not.toBeChecked();
    expect(box).toHaveAccessibleDescription(/Anonymizing a record removes the value/);
    await user.click(box);
    expect(await save()).toEqual({ name: "loyalty_tier", body: { personal_data: true } });
  });

  it("sends only what was changed, also for a field this form could not create", async () => {
    const { patched } = useFieldBackend([fromFile]);
    const { user, save } = await open(fromFile, patched);
    expect(screen.getByRole("switch", { name: "Contains personal data" })).toBeChecked();
    expect(screen.getByRole("combobox", { name: "Type" })).toHaveTextContent("multi_select");
    await user.click(screen.getByRole("switch", { name: "Required" }));
    expect(await save()).toEqual({ name: "Tier", body: { required: true } });
  });

  it("sends every change", async () => {
    const field = { ...tierField, help_text: "Pick one." };
    const { patched } = useFieldBackend([field]);
    const { user, save } = await open(field, patched);
    await user.type(screen.getByLabelText("Label"), "s");
    await user.type(screen.getByLabelText("Options (one per line)"), "\nTin");
    await user.click(screen.getByRole("switch", { name: "Show in list" }));
    await user.clear(screen.getByLabelText("Help text (optional)"));
    expect(await save()).toEqual({
      name: "loyalty_tier",
      body: {
        label: "Loyalty tiers",
        options: ["Bronze", "Silver", "Gold", "Tin"],
        in_list_view: false,
        help_text: "",
      },
    });
  });
});

describe("old values of a deactivated field", () => {
  const old: CustomFieldValues = {
    records: 3,
    deleted_type: "data",
    clearing: false,
    personal_data: false,
  };

  it("says that the same type brings them back and another type does not", async () => {
    const user = userEvent.setup();
    useFieldBackend([], old);
    renderDialog();
    await user.type(screen.getByLabelText("Label"), "Tier");
    expect(
      await screen.findByText(
        "3 records still have a value of the deactivated field “tier”. The values come back with this field.",
      ),
    ).toBeVisible();
    await user.click(screen.getByRole("combobox", { name: "Type" }));
    await user.click(await screen.findByRole("option", { name: "int" }));
    expect(await screen.findByText(/had the type “data”/)).toBeVisible();
  });

  it("says once why the server refused the type", async () => {
    const user = userEvent.setup();
    useFieldBackend([], old);
    server.use(
      http.post("/api/v1/meta/:entity/custom-fields", () =>
        HttpResponse.json(
          { errors: [{ field: "type", message: "Records have old values" }] },
          { status: 400 },
        ),
      ),
    );
    renderDialog();
    await user.type(screen.getByLabelText("Label"), "Tier");
    await user.click(screen.getByRole("combobox", { name: "Type" }));
    await user.click(await screen.findByRole("option", { name: "int" }));
    await screen.findByText(/had the type “data”/);
    await user.click(screen.getByRole("button", { name: "Add field" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/had the type “data”/);
    expect(screen.queryByText("Records have old values")).toBeNull();
  });

  it("clears them only after a confirmation that names the field and the number", async () => {
    const user = userEvent.setup();
    const { cleared } = useFieldBackend([], old);
    renderDialog();
    await user.type(screen.getByLabelText("Label"), "Tier");
    await user.click(await screen.findByRole("button", { name: "Clear the old values" }));
    const dialog = await screen.findByRole("alertdialog", {
      name: "Clear the old values of “tier”?",
    });
    expect(within(dialog).getByText(/3 records lose their value/)).toBeVisible();
    expect(cleared).toHaveLength(0);
    await user.click(within(dialog).getByRole("button", { name: "Clear the old values" }));
    await waitFor(() => expect(cleared).toEqual([{ name: "tier", body: { records: 3 } }]));
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: "Clear the old values" })).toBeNull(),
    );
    expect(useUiStore.getState().toasts.map((toast) => toast.title)).toContain(
      "The old values of “tier” are cleared.",
    );
  });

  it("shows the progress of a clearing that runs in the background", async () => {
    const user = userEvent.setup();
    useFieldBackend([], { ...old, clearing: true });
    renderDialog();
    await user.type(screen.getByLabelText("Label"), "Tier");
    expect(await screen.findByText(/are being cleared: 3 records are left/)).toBeVisible();
    expect(screen.queryByRole("button", { name: "Clear the old values" })).toBeNull();
  });

  it("offers to clear again when the clearing stands still", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    const { cleared } = useFieldBackend([], { ...old, clearing: true });
    renderDialog();
    await user.type(screen.getByLabelText("Label"), "Tier");
    await screen.findByText(/are being cleared: 3 records are left/);
    await act(() => vi.advanceTimersByTimeAsync(60_000));
    expect(screen.queryByRole("button", { name: "Clear the old values" })).toBeNull();
    await act(() => vi.advanceTimersByTimeAsync(31_000));
    expect(screen.getByText(/has not moved for a while: 3 records are left/)).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Clear the old values" }));
    const dialog = await screen.findByRole("alertdialog");
    await user.click(within(dialog).getByRole("button", { name: "Clear the old values" }));
    await waitFor(() => expect(cleared).toEqual([{ name: "tier", body: { records: 3 } }]));
  });

  it.each([
    ["select", true],
    ["data", false],
  ])("warns about other options for a %s field: %s", async (type, warns) => {
    const user = userEvent.setup();
    useFieldBackend([], { ...old, deleted_type: type });
    renderDialog();
    await user.type(screen.getByLabelText("Label"), "Tier");
    if (type !== "data") {
      await user.click(screen.getByRole("combobox", { name: "Type" }));
      await user.click(await screen.findByRole("option", { name: type }));
    }
    await screen.findByText(/The values come back with this field/);
    expect(screen.queryByText(/may not be among the new options/) !== null).toBe(warns);
  });

  describe("that held personal data", () => {
    const personal = { ...old, personal_data: true };
    const box = () => screen.getByRole("switch", { name: "Contains personal data" });
    const why = /held personal data, so this one starts with “Contains personal data” on/;

    it("turns the switch on again and says why", async () => {
      const user = userEvent.setup();
      const { posted } = useFieldBackend([], personal);
      renderDialog();
      await user.type(screen.getByLabelText("Label"), "Tier");
      expect(await screen.findByText(why)).toBeVisible();
      expect(box()).toBeChecked();
      // With another type nothing comes back.
      await user.click(screen.getByRole("combobox", { name: "Type" }));
      await user.click(await screen.findByRole("option", { name: "int" }));
      expect(box()).not.toBeChecked();
      expect(screen.queryByText(why)).toBeNull();
      await user.click(screen.getByRole("button", { name: "Add field" }));
      await waitFor(() => expect(posted).toHaveLength(1));
      // Nobody decided, so the server does, even if the form knew nothing yet.
      expect(posted[0]).not.toHaveProperty("personal_data");
    });

    it("lets the administrator turn it off", async () => {
      const user = userEvent.setup();
      const { posted } = useFieldBackend([], personal);
      renderDialog();
      await user.type(screen.getByLabelText("Label"), "Tier");
      await screen.findByText(why);
      await user.click(box());
      expect(box()).not.toBeChecked();
      await user.click(screen.getByRole("button", { name: "Add field" }));
      await waitFor(() => expect(posted).toHaveLength(1));
      expect(posted[0]).toMatchObject({ personal_data: false });
    });
  });

  it("gives the focus back to the button after Escape", async () => {
    const user = userEvent.setup();
    useFieldBackend([tierField], old);
    renderDialog();
    await user.type(screen.getByLabelText("Label"), "Tier");
    const clear = await screen.findByRole("button", { name: "Clear the old values" });
    await user.click(clear);
    await screen.findByRole("alertdialog");
    await user.keyboard("{Escape}");
    await waitFor(() => expect(clear).toHaveFocus());

    await user.click(screen.getByRole("tab", { name: /Fields \(1\)/ }));
    const deactivate = await screen.findByRole("button", { name: "Deactivate loyalty_tier" });
    await user.click(deactivate);
    await screen.findByRole("alertdialog");
    await user.keyboard("{Escape}");
    await waitFor(() => expect(deactivate).toHaveFocus());
  });

  it("is quiet about the name of a field that exists", async () => {
    const user = userEvent.setup();
    useFieldBackend([tierField], {
      records: 3,
      deleted_type: null,
      clearing: false,
      personal_data: false,
    });
    renderDialog();
    await screen.findByRole("tab", { name: /Fields \(1\)/ });
    await user.type(screen.getByLabelText("Label"), "Loyalty tier");
    // Another name is asked about, so the silence before was an answer.
    await user.type(screen.getByLabelText("Label"), "s");
    expect(await screen.findByText(/under the name “loyalty_tiers”/)).toBeVisible();
    expect(screen.queryByText(/“loyalty_tier”/)).toBeNull();
  });
});

const table = (name: string, label: string, target: string, read_only = false) => ({
  name,
  label,
  target,
  read_only,
  type: "table",
});

/** The fields of the customized entity, for the row types the dialog offers. */
function useTables(fields: ReturnType<typeof table>[]): void {
  server.use(
    http.get("/api/v1/meta/:entity", () =>
      HttpResponse.json({ key: ENTITY, label: "Customer", fields, views: {} }),
    ),
  );
}

describe("fields of rows", () => {
  it("offers the row types of the document's tables and adds to the chosen one", async () => {
    const user = userEvent.setup();
    useFieldBackend();
    useTables([
      table("lines", "Lines", "test.Line"),
      table("extra_lines", "Extras", "test.Line"),
      table("taxes", "Taxes", "test.Tax", true),
    ]);
    const paths: string[] = [];
    server.events.on("request:start", ({ request }) => {
      paths.push(`${request.method} ${new URL(request.url).pathname}`);
    });
    renderDialog();

    const owner = await screen.findByRole("combobox", { name: "Fields of" });
    expect(owner).toHaveTextContent("Customer");
    expect(screen.getByText(/^Taxes: the system fills these rows/)).toBeVisible();
    await user.click(screen.getByRole("tab", { name: "Layout" }));
    await user.click(owner);
    expect(screen.queryByRole("option", { name: /Taxes/ })).toBeNull();
    await user.click(await screen.findByRole("option", { name: "Customer: Lines, Extras" }));

    // Rows have no list, layout or overrides of their own.
    expect(screen.queryByRole("switch", { name: "Show in list" })).toBeNull();
    expect(screen.queryByRole("tab", { name: "Layout" })).toBeNull();
    expect(screen.queryByRole("tab", { name: "Overrides" })).toBeNull();
    await user.type(screen.getByLabelText("Label"), "Zone");
    await user.click(screen.getByRole("button", { name: "Add field" }));
    await waitFor(() => expect(paths).toContain("POST /api/v1/meta/test.Line/custom-fields"));
    server.events.removeAllListeners();
  });

  const zone: CustomField = { ...tierField, type: "data", options: null, label: "Zone" };
  /** Opens the dialog on the row fields of the one table. */
  async function ofRows(user: ReturnType<typeof userEvent.setup>): Promise<void> {
    await user.click(await screen.findByRole("combobox", { name: "Fields of" }));
    await user.click(await screen.findByRole("option", { name: "Customer: Lines" }));
  }

  it("speaks of rows, and warns that a required one needs a default", async () => {
    const user = userEvent.setup();
    useFieldBackend([zone], {
      records: 3,
      deleted_type: null,
      clearing: false,
      personal_data: false,
    });
    useTables([table("lines", "Lines", "test.Line")]);
    renderDialog();
    expect(screen.getByRole("dialog")).toHaveTextContent("appear in the form, list, and filters");
    const warning = /Without a default, the documents the application makes itself/;
    // A document's own field: the form asks for it, so there is nothing to warn about.
    await user.click(screen.getByRole("switch", { name: "Required" }));
    expect(screen.queryByText(warning)).toBeNull();
    await ofRows(user);
    expect(screen.getByRole("dialog")).toHaveTextContent("appear as columns of the table");

    const required = screen.getByRole("switch", { name: "Required" });
    expect(screen.queryByText(warning)).toBeNull();
    await user.click(required);
    expect(required).toHaveAccessibleDescription(warning);
    await user.type(screen.getByLabelText("Default value (optional)"), "north");
    expect(screen.queryByText(warning)).toBeNull();

    await user.click(screen.getByRole("tab", { name: /Fields \(/ }));
    await user.click(await screen.findByRole("button", { name: "Deactivate loyalty_tier" }));
    const confirm = await screen.findByRole("alertdialog");
    expect(await within(confirm).findByText("3 rows have a value in this field.")).toBeVisible();
    expect(confirm).toHaveTextContent("The column disappears from the table");
  });

  it("speaks of the rows that still hold an old value", async () => {
    const user = userEvent.setup();
    useFieldBackend([], {
      records: 2,
      deleted_type: "int",
      clearing: false,
      personal_data: false,
    });
    useTables([table("lines", "Lines", "test.Line")]);
    renderDialog();
    await ofRows(user);
    await user.type(screen.getByLabelText("Label"), "Zone");
    expect(await screen.findByText(/^2 rows still have a value/)).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Clear the old values" }));
    expect(await screen.findByRole("alertdialog")).toHaveTextContent("2 rows lose their value");
  });

  it("speaks of rows while it counts them, and of rows that keep an old value", async () => {
    const user = userEvent.setup();
    useFieldBackend([zone], {
      records: 2,
      deleted_type: "select",
      clearing: false,
      personal_data: false,
    });
    useTables([table("lines", "Lines", "test.Line")]);
    renderDialog();
    await ofRows(user);
    await user.type(screen.getByLabelText("Label"), "Zone");
    await user.click(screen.getByRole("combobox", { name: "Type" }));
    await user.click(await screen.findByRole("option", { name: "select" }));
    expect(await screen.findByText(/Those rows keep their old value/)).toBeVisible();

    server.use(
      http.get("/api/v1/meta/:entity/custom-fields/:name/values", () => delay("infinite")),
    );
    await user.click(screen.getByRole("tab", { name: /Fields \(/ }));
    await user.click(await screen.findByRole("button", { name: "Deactivate loyalty_tier" }));
    const confirm = await screen.findByRole("alertdialog");
    expect(await within(confirm).findByRole("status")).toHaveTextContent("Counting the rows");
  });

  it("starts over when another owner is chosen", async () => {
    const user = userEvent.setup();
    useFieldBackend([zone]);
    useTables([table("lines", "Lines", "test.Line")]);
    renderDialog();
    await screen.findByRole("combobox", { name: "Fields of" });
    await user.type(screen.getByLabelText("Label"), "Half typed");
    await ofRows(user);
    expect(screen.getByLabelText("Label")).toHaveValue("");

    await user.click(screen.getByRole("tab", { name: /Fields \(/ }));
    await user.click(await screen.findByRole("button", { name: "Edit loyalty_tier" }));
    expect(screen.getByRole("tab", { name: "Edit field" })).toBeVisible();
    await user.click(screen.getByRole("combobox", { name: "Fields of" }));
    await user.click(await screen.findByRole("option", { name: "Customer" }));
    // The field of the rows is not one of the document's.
    expect(screen.getByRole("tab", { name: "Add field" })).toBeVisible();
    expect(screen.getByLabelText("Label")).toHaveValue("");
    expect(screen.queryByRole("button", { name: "Cancel editing" })).toBeNull();
  });

  it("reads the documents again after a change to their rows", async () => {
    const user = userEvent.setup();
    useFieldBackend();
    useTables([table("lines", "Lines", "test.Line")]);
    const paths: string[] = [];
    server.events.on("request:start", ({ request }) => {
      paths.push(`${request.method} ${new URL(request.url).pathname}`);
    });
    renderDialog();
    await ofRows(user);
    await user.type(screen.getByLabelText("Label"), "Zone");
    paths.length = 0;
    await user.click(screen.getByRole("button", { name: "Add field" }));
    // The columns of the document's tables are part of its own description.
    await waitFor(() => expect(paths).toContain("GET /api/v1/meta/test.Customer"));
    server.events.removeAllListeners();
  });

  it("offers none where there is no table", async () => {
    useFieldBackend();
    useTables([]);
    renderDialog();
    expect(await screen.findByRole("tab", { name: "Layout" })).toBeVisible();
    expect(screen.queryByRole("combobox", { name: "Fields of" })).toBeNull();
  });
});

describe("the default of a field", () => {
  async function fill(user: ReturnType<typeof userEvent.setup>, type: string): Promise<void> {
    await user.type(screen.getByLabelText("Label"), "Zone");
    await user.click(screen.getByRole("combobox", { name: "Type" }));
    await user.click(await screen.findByRole("option", { name: type }));
  }
  const add = (user: ReturnType<typeof userEvent.setup>) =>
    user.click(screen.getByRole("button", { name: "Add field" }));
  const input = () => screen.getByLabelText("Default value (optional)");

  it("is checked against the type before it is sent", async () => {
    const user = userEvent.setup();
    const { posted } = useFieldBackend();
    useTables([]);
    renderDialog();
    await fill(user, "int");
    await user.type(input(), "3.5");
    await add(user);
    expect(await screen.findByText("Enter a whole number.")).toBeVisible();
    expect(input()).toHaveAccessibleDescription(/Enter a whole number/);
    expect(posted).toHaveLength(0);

    await user.clear(input());
    await user.type(input(), "3");
    await add(user);
    await waitFor(() => expect(posted[0]).toMatchObject({ default: 3 }));
  });

  it.each([
    ["decimal", "1,50", "1.50"],
    ["data", "north", "north"],
  ])("of a %s field is sent as the server reads it", async (type, typed, sent) => {
    const user = userEvent.setup();
    const { posted } = useFieldBackend();
    useTables([]);
    renderDialog();
    await fill(user, type);
    await user.type(input(), typed);
    await add(user);
    await waitFor(() => expect(posted[0]).toMatchObject({ default: sent }));
  });

  it("is picked for a check field, with the keyboard too", async () => {
    const user = userEvent.setup();
    const { posted } = useFieldBackend();
    useTables([]);
    renderDialog();
    await fill(user, "check");
    expect(input()).toHaveTextContent("No default");
    input().focus();
    await user.keyboard("{Enter}");
    await user.click(await screen.findByRole("option", { name: "Yes" }));
    await add(user);
    await waitFor(() => expect(posted[0]).toMatchObject({ default: true }));
  });

  it("is one of the choices of a select field", async () => {
    const user = userEvent.setup();
    const { posted } = useFieldBackend();
    useTables([]);
    renderDialog();
    await fill(user, "select");
    await user.type(screen.getByLabelText("Options (one per line)"), "A\nB");
    await user.click(input());
    await user.click(await screen.findByRole("option", { name: "B" }));
    // The choice is taken away again: the default no longer is one.
    await user.clear(screen.getByLabelText("Options (one per line)"));
    await user.type(screen.getByLabelText("Options (one per line)"), "A");
    await add(user);
    expect(await screen.findByText("Choose one of the options.")).toBeVisible();
    expect(posted).toHaveLength(0);
  });

  it("is emptied when the type changes", async () => {
    const user = userEvent.setup();
    useFieldBackend();
    useTables([]);
    renderDialog();
    await fill(user, "data");
    await user.type(input(), "north");
    await user.click(screen.getByRole("combobox", { name: "Type" }));
    await user.click(await screen.findByRole("option", { name: "int" }));
    expect(input()).toHaveValue("");
  });

  it("is removed by emptying it, and left alone when not touched", async () => {
    const user = userEvent.setup();
    const zone: CustomField = { ...tierField, type: "data", options: null, default: "north" };
    const { patched } = useFieldBackend([zone]);
    useTables([]);
    renderDialog();
    await user.click(screen.getByRole("tab", { name: /Fields/ }));
    await user.click(await screen.findByRole("button", { name: "Edit loyalty_tier" }));
    expect(input()).toHaveValue("north");
    await user.clear(screen.getByLabelText("Label"));
    await user.type(screen.getByLabelText("Label"), "Zone");
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(patched).toHaveLength(1));
    expect(patched[0]).toEqual({ name: "loyalty_tier", body: { label: "Zone" } });

    await user.click(await screen.findByRole("button", { name: "Edit loyalty_tier" }));
    await user.clear(input());
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(patched).toHaveLength(2));
    expect(patched[1]).toEqual({ name: "loyalty_tier", body: { default: null } });
  });

  it("is checked again when the choices change under it", async () => {
    const user = userEvent.setup();
    const { patched } = useFieldBackend([{ ...tierField, default: "Gold" }]);
    useTables([]);
    renderDialog();
    await user.click(screen.getByRole("tab", { name: /Fields/ }));
    await user.click(await screen.findByRole("button", { name: "Edit loyalty_tier" }));
    await user.clear(screen.getByLabelText("Options (one per line)"));
    await user.type(screen.getByLabelText("Options (one per line)"), "Bronze\nSilver");
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    expect(await screen.findByText("Choose one of the options.")).toBeVisible();
    expect(input()).toHaveFocus();
    expect(patched).toHaveLength(0);
  });

  it("takes the focus when it is refused, and names its hint once", async () => {
    const user = userEvent.setup();
    useFieldBackend();
    useTables([]);
    renderDialog();
    await fill(user, "int");
    const hint = input().getAttribute("aria-describedby");
    expect(hint?.split(" ")).toHaveLength(1);
    await user.type(input(), "3.5");
    await add(user);
    await waitFor(() => expect(input()).toHaveFocus());
    expect(new Set(input().getAttribute("aria-describedby")?.split(" ")).size).toBe(2);
  });

  it("leaves the focus on an earlier field that is wrong too", async () => {
    const user = userEvent.setup();
    useFieldBackend();
    useTables([]);
    renderDialog();
    await user.click(screen.getByRole("combobox", { name: "Type" }));
    await user.click(await screen.findByRole("option", { name: "int" }));
    await user.type(input(), "3.5");
    await add(user);
    expect(await screen.findByText("Enter a whole number.")).toBeVisible();
    await waitFor(() => expect(screen.getByLabelText("Label")).toHaveFocus());
  });

  it("of a decimal field is edited with the language's decimal sign", async () => {
    const weight: CustomField = { ...tierField, type: "decimal", options: null, default: "12.5" };
    useFieldBackend();
    renderWithProviders(
      <CustomFieldForm entity={ENTITY} editing={weight} pending={false} onSubmit={vi.fn()} />,
      { language: "hu" },
    );
    await waitFor(() => expect(document.getElementById("custom-default")).toHaveValue("12,5"));
  });

  it("shows why the server refused it", async () => {
    const user = userEvent.setup();
    useFieldBackend();
    useTables([]);
    server.use(
      http.post("/api/v1/meta/:entity/custom-fields", () =>
        HttpResponse.json(
          { errors: [{ field: "default", message: "not a value of a date field" }] },
          { status: 400 },
        ),
      ),
    );
    renderDialog();
    await fill(user, "data");
    await add(user);
    expect(await screen.findByText("not a value of a date field")).toBeVisible();
    expect(input()).toHaveAttribute("aria-invalid", "true");
    expect(input()).toHaveFocus();
  });
});
