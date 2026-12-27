import type { EntityMeta } from "@justerp/engine";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import { server } from "../test/msw/server.js";
import { renderWithProviders } from "../test/render.js";
import { FormView } from "./FormView.js";

const ENTITY = "test.Note";
const RECORD = { id: "n-1", name: "NOTE-1", title: "Milk", version: 1 };

type Rights = Record<"create" | "write", boolean>;

/** `roles` is what the roles allow, `record` what the server says about the record. */
function useBackend(roles: Rights, record?: { write: boolean }): { saved: unknown[] } {
  const saved: unknown[] = [];
  const meta: EntityMeta = {
    key: ENTITY,
    module: "test",
    table: "test.note",
    label: "Note",
    metadata_version: 1,
    caller_rights: roles,
    fields: [{ name: "title", type: "data", label: "Title", required: true }],
    views: {},
  };
  server.use(
    http.get(`/api/v1/meta/${ENTITY}`, () => HttpResponse.json(meta)),
    http.get(`/api/v1/meta/${ENTITY}/views/form`, () => HttpResponse.json({}, { status: 404 })),
    http.get(`/api/v1/settings/${ENTITY}`, () => HttpResponse.json(RECORD)),
    http.get(`/api/v1/resource/${ENTITY}/:id`, () => HttpResponse.json(RECORD)),
    http.get(`/api/v1/resource/${ENTITY}/:id/:part`, () =>
      HttpResponse.json({ items: [], next_cursor: null }),
    ),
    http.patch(`/api/v1/resource/${ENTITY}/:id`, async ({ request }) => {
      const body = (await request.json()) as object;
      saved.push(body);
      return HttpResponse.json({ ...RECORD, ...body, version: 2 });
    }),
  );
  if (record !== undefined) {
    server.use(http.get(`/api/v1/resource/${ENTITY}/:id/rights`, () => HttpResponse.json(record)));
  }
  return { saved };
}

function renderForm(documentId: string | null, settings = false): void {
  renderWithProviders(<FormView entity={ENTITY} documentId={documentId} settings={settings} />);
}

const title = (): Promise<HTMLElement> => screen.findByRole("textbox", { name: /Title/ });

async function expectLocked(reason: string): Promise<void> {
  expect(await screen.findByTestId("form-lock-reason")).toHaveTextContent(reason);
  expect(await title()).toHaveAttribute("readonly");
  expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
}

describe("a form without the right to save it", () => {
  const nothing: Rights = { create: false, write: false };
  const all: Rights = { create: true, write: true };

  it("can be read, and says why nothing can be typed", async () => {
    useBackend(nothing, { write: false });
    renderForm("n-1");
    await expectLocked("You can read this, but not change it.");
    expect(await title()).toHaveValue("Milk");
  });

  it("opens for a record that was shared for editing", async () => {
    const { saved } = useBackend(nothing, { write: true });
    const user = userEvent.setup();
    renderForm("n-1");
    await waitFor(async () => expect(await title()).not.toHaveAttribute("readonly"));
    expect(screen.queryByTestId("form-lock-reason")).not.toBeInTheDocument();
    await user.type(await title(), "!");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(saved).toEqual([{ title: "Milk!", version: 1 }]));
  });

  it("closes for a record that a rule keeps from the user", async () => {
    useBackend(all, { write: false });
    renderForm("n-1");
    await expectLocked("You can read this, but not change it.");
  });

  it("goes by the roles while the server does not say", async () => {
    useBackend(nothing);
    renderForm("n-1");
    await expectLocked("You can read this, but not change it.");
  });

  it("concerns new records too", async () => {
    useBackend({ create: false, write: true });
    renderForm(null);
    await expectLocked("You cannot create records of this kind.");
  });

  it("concerns settings, which nobody creates", async () => {
    const asked: string[] = [];
    useBackend({ create: true, write: false });
    server.use(
      http.get(`/api/v1/resource/${ENTITY}/:id/rights`, ({ request }) => {
        asked.push(request.url);
        return HttpResponse.json({ write: true });
      }),
    );
    renderForm(null, true);
    await expectLocked("You can read this, but not change it.");
    expect(asked).toEqual([]);
  });
});
