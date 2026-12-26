import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, describe, expect, it, vi } from "vitest";
import { fakeBackend } from "../test/msw/handlers.js";
import { server } from "../test/msw/server.js";
import {
  ITEM,
  itemMeta,
  itemRecords,
  ORDER,
  orderFormView,
  orderMeta,
  orderRecords,
} from "../test/orderFixtures.js";
import { renderWithProviders } from "../test/render.js";
import { usePhoneViewport } from "../test/viewport.js";
import { FormView } from "./FormView.js";

function useOrders(): { saved: Record<string, unknown>[] } {
  const saved: Record<string, unknown>[] = [];
  server.use(
    // First match wins: this one records what the form sends.
    http.patch(`/api/v1/resource/${ORDER}/order-1`, async ({ request }) => {
      const body = (await request.json()) as Record<string, unknown>;
      saved.push(body);
      return HttpResponse.json({ ...orderRecords[0], ...body, version: 2 });
    }),
    ...fakeBackend(ITEM, { meta: itemMeta, records: itemRecords }),
    ...fakeBackend(ORDER, { meta: orderMeta, formView: orderFormView, records: orderRecords }),
  );
  return { saved };
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("<FormView> on a phone", () => {
  it("offers Save once, in the bar that also keeps the grand total in view", async () => {
    usePhoneViewport();
    useOrders();
    renderWithProviders(<FormView entity={ORDER} documentId="order-1" />);

    const bar = await screen.findByRole("group", { name: "Form actions" });
    expect(screen.getAllByRole("button", { name: "Save" })).toHaveLength(1);
    expect(within(bar).getByRole("button", { name: "Save" })).toBeInTheDocument();
    expect(bar).toHaveTextContent("Grand total$1,026.90");
  });

  it.each(["phone", "wide screen"])("says Draft once on a phone (%s)", async (device) => {
    if (device === "phone") usePhoneViewport();
    server.use(
      ...fakeBackend(ITEM, { meta: itemMeta, records: itemRecords }),
      ...fakeBackend(ORDER, {
        meta: { ...orderMeta, is_submittable: true },
        formView: orderFormView,
        records: [{ ...orderRecords[0], status: "Draft", docstatus: 0 }],
      }),
    );
    renderWithProviders(<FormView entity={ORDER} documentId="order-1" />);
    expect(await screen.findAllByText("Draft")).toHaveLength(device === "phone" ? 1 : 2);
  });

  it("has no action bar on wide screens", async () => {
    useOrders();
    renderWithProviders(<FormView entity={ORDER} documentId="order-1" />);

    expect(await screen.findByRole("button", { name: "Save" })).toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "Form actions" })).not.toBeInTheDocument();
    expect(screen.getByRole("table", { name: "Lines" })).toBeInTheDocument();
  });

  it("saves reordered rows with their ids, and marks the totals as pending until then", async () => {
    usePhoneViewport();
    const { saved } = useOrders();
    const user = userEvent.setup();
    renderWithProviders(<FormView entity={ORDER} documentId="order-1" />);

    expect(await screen.findByRole("button", { name: /Edit row 1: ?Bolt M8/ })).toBeInTheDocument();
    const totals = screen.getByRole("region", { name: "Totals" });
    expect(totals).toHaveTextContent("Tax total$2.00");
    expect(totals).not.toHaveTextContent("Totals update when you save.");
    await user.click(screen.getByRole("button", { name: "Actions for row 1" }));
    await user.click(await screen.findByRole("menuitem", { name: "Move down" }));
    expect(totals).toHaveTextContent("Totals update when you save.");
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(saved).toHaveLength(1));
    expect(saved[0]?.lines).toMatchObject([{ id: "line-2" }, { id: "line-1" }]);
  });
});
