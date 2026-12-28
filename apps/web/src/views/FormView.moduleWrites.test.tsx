import { defineFrontendModule, frontendRegistry, type WidgetProps } from "@justerp/engine";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import type { JSX } from "react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { customerFormView, customerListView, customerMeta } from "../test/fixtures.js";
import { fakeBackend } from "../test/msw/handlers.js";
import { server } from "../test/msw/server.js";
import { renderWithProviders } from "../test/render.js";
import { FormView } from "./FormView.js";

const ENTITY = "test.Customer";
const STORED = {
  id: "c1",
  name: "CUST-1",
  version: 1,
  customer_name: "Alfa",
  email: "old@example.com",
  status: "Lead",
};

/** A widget that brings the e-mail address along, like a customer on an invoice. */
function Bringer({ setFormValue }: WidgetProps): JSX.Element {
  return (
    <>
      <button type="button" onClick={() => setFormValue?.("email", null, { unknown: true })}>
        Ask
      </button>
      <button type="button" onClick={() => setFormValue?.("email", "new@example.com")}>
        Answer
      </button>
    </>
  );
}

let sent: Record<string, unknown>[] = [];
/** The answer to a save waits for it. */
let held: Promise<void> | undefined;

function openForm(documentId: string | null): void {
  const store = async ({ request }: { request: Request }): Promise<Response> => {
    const body = (await request.json()) as Record<string, unknown>;
    sent.push(body);
    const answer = { ...STORED, ...body, version: sent.length + 1 };
    await held;
    return HttpResponse.json(answer);
  };
  server.use(
    http.post(`/api/v1/resource/${ENTITY}`, store),
    http.patch(`/api/v1/resource/${ENTITY}/c1`, store),
    ...fakeBackend(ENTITY, {
      meta: customerMeta,
      formView: customerFormView,
      listView: customerListView,
      records: [STORED],
    }),
  );
  renderWithProviders(<FormView entity={ENTITY} documentId={documentId} />);
}

async function press(name: string): Promise<void> {
  await userEvent.click(await screen.findByRole("button", { name }));
}

async function saved(count = 1): Promise<Record<string, unknown> | undefined> {
  await press("Save");
  await waitFor(() => expect(sent).toHaveLength(count));
  return sent.at(-1);
}

describe("<FormView> with a widget that writes other fields", () => {
  beforeEach(() => {
    sent = [];
    held = undefined;
    frontendRegistry.registerModule(
      defineFrontendModule({
        name: "bringer",
        widgets: { [`${ENTITY}.phone`]: Bringer },
        slots: {},
        routes: [],
        navigation: [],
      }),
    );
  });
  afterEach(() => {
    frontendRegistry.unregisterModule("bringer");
  });

  it("says on a new record that the person emptied what the widget filled in", async () => {
    openForm(null);
    await userEvent.type(await screen.findByLabelText(/Customer name/), "Beta");
    await press("Answer");
    await userEvent.clear(screen.getByLabelText(/Email/));

    expect(await saved()).toHaveProperty("email", null);
  });

  it("leaves a field that nobody touched out of a new record", async () => {
    openForm(null);
    await userEvent.type(await screen.findByLabelText(/Customer name/), "Beta");

    expect(await saved()).not.toHaveProperty("email");
  });

  it("leaves a value that is still to come out of the save", async () => {
    openForm("c1");
    await waitFor(() => expect(screen.getByLabelText(/Email/)).toHaveValue("old@example.com"));
    await press("Ask");
    expect(screen.getByLabelText(/Email/)).toHaveValue("");

    expect(await saved()).not.toHaveProperty("email");
  });

  it("sends what was typed while the value was still to come", async () => {
    openForm("c1");
    await waitFor(() => expect(screen.getByLabelText(/Email/)).toHaveValue("old@example.com"));
    await press("Ask");
    await userEvent.type(screen.getByLabelText(/Email/), "typed@example.com");

    expect(await saved()).toHaveProperty("email", "typed@example.com");
  });

  it("sends the field again once the form shows what was saved", async () => {
    openForm("c1");
    await waitFor(() => expect(screen.getByLabelText(/Email/)).toHaveValue("old@example.com"));
    await press("Ask");
    expect(await saved()).not.toHaveProperty("email");
    await waitFor(() => expect(screen.getByLabelText(/Email/)).toHaveValue("old@example.com"));
    await userEvent.type(screen.getByLabelText(/Customer name/), "x");

    expect(await saved(2)).toHaveProperty("email", "old@example.com");
  });

  it("still leaves out a value that is to come when a save ends before it", async () => {
    let answer: () => void = () => undefined;
    held = new Promise((resolve) => {
      answer = resolve;
    });
    openForm("c1");
    const name = await screen.findByLabelText(/Customer name/);
    await waitFor(() => expect(name).toHaveValue("Alfa"));
    await userEvent.type(name, "x");
    expect(await saved()).toHaveProperty("email", "old@example.com");
    await press("Ask");
    answer();
    await waitFor(() => expect(screen.getByRole("button", { name: "Save" })).toBeEnabled());
    expect(screen.getByLabelText(/Email/)).toHaveValue("");

    expect(await saved(2)).not.toHaveProperty("email");
  });
});
