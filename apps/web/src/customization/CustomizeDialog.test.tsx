import { useSessionStore, useUiStore, type CustomField } from "@justerp/engine";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { beforeEach, describe, expect, it } from "vitest";
import { server } from "../test/msw/server.js";
import { renderWithProviders } from "../test/render.js";
import { CustomizeButton, CustomizeDialog } from "./CustomizeDialog.js";

const ENTITY = "test.Customer";

const tierField: CustomField = {
  name: "loyalty_tier",
  type: "select",
  label: "Loyalty tier",
  options: ["Bronze", "Silver", "Gold"],
  required: false,
  in_list_view: true,
  in_filter: true,
  help_text: null,
};

/**
 * Stateful stub for the custom-field endpoints. `posted` and `deleted`
 * record writes; `fields` is the list GET returns (POST appends to it so
 * the list tab reflects the creation after the mutation invalidates).
 */
function useFieldBackend(initial: CustomField[] = []) {
  let fields = [...initial];
  const posted: unknown[] = [];
  const deleted: string[] = [];
  server.resetHandlers();
  server.use(
    http.get("/api/v1/meta/:entity/custom-fields", () => HttpResponse.json(fields)),
    http.post("/api/v1/meta/:entity/custom-fields", async ({ request }) => {
      const body = (await request.json()) as CustomField;
      posted.push(body);
      fields = [...fields, tierField];
      return HttpResponse.json(tierField, { status: 201 });
    }),
    http.patch("/api/v1/meta/:entity/custom-fields/:name", () => HttpResponse.json(tierField)),
    http.delete("/api/v1/meta/:entity/custom-fields/:name", ({ params }) => {
      deleted.push(params.name as string);
      fields = fields.filter((field) => field.name !== params.name);
      return new HttpResponse(null, { status: 204 });
    }),
  );
  return { posted, deleted };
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
    await user.click(screen.getByRole("button", { name: "Add field" }));

    await waitFor(() => expect(posted).toHaveLength(1));
    expect(posted[0]).toMatchObject({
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

  it("maps duplicate-name errors onto the name control", async () => {
    const user = userEvent.setup();
    server.resetHandlers();
    server.use(
      http.get("/api/v1/meta/:entity/custom-fields", () => HttpResponse.json([])),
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
});
