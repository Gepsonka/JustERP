import type { WorkflowDefinition } from "@justerp/engine";
import { StatusBadge } from "@justerp/ui";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { axe } from "vitest-axe";
import { fakeBackend } from "../test/msw/handlers.js";
import { server } from "../test/msw/server.js";
import {
  ITEM,
  itemMeta,
  itemRecords,
  ORDER,
  orderMeta,
  orderRecords,
} from "../test/orderFixtures.js";
import { renderWithProviders } from "../test/render.js";
import { usePhoneViewport } from "../test/viewport.js";
import { ListView } from "./ListView.js";

beforeEach(() => {
  usePhoneViewport();
  server.use(
    ...fakeBackend(ITEM, { meta: itemMeta, records: itemRecords }),
    ...fakeBackend(ORDER, { meta: orderMeta, records: orderRecords }),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function card(name: RegExp): HTMLElement {
  const item = screen.getByRole("link", { name }).closest("li");
  if (item === null) throw new Error("the record is not in a card");
  return item;
}

describe("<ListView> on a phone", () => {
  it("builds cards from metadata: title, status badge and formatted fields", async () => {
    const { container } = renderWithProviders(<ListView entity={ORDER} />);

    const link = await screen.findByRole("link", { name: /ORD-0001/ });
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    expect(link).toHaveAttribute("href", `/app/${ORDER}/order-1`);
    // `status` is the state, although `kind` is the first select column.
    expect(within(link).getByText("Draft")).toBeInTheDocument();
    expect(link).toHaveTextContent("KindRetail");
    expect(link).toHaveTextContent("ReferenceSpring");
    expect(link).toHaveTextContent("Order date03/01/2026");
    expect((await axe(container)).violations).toEqual([]);
  });

  it("names linked records with one request for the whole page", async () => {
    const requests: string[] = [];
    server.use(
      http.get(`/api/v1/resource/${ITEM}`, ({ request }) => {
        requests.push(new URL(request.url).searchParams.get("filters") ?? "");
        return HttpResponse.json({ items: itemRecords, next_cursor: null });
      }),
    );
    renderWithProviders(<ListView entity={ORDER} />);

    await waitFor(() => expect(card(/ORD-0001/)).toHaveTextContent("Main itemBolt M8"));
    expect(card(/ORD-0002/)).toHaveTextContent("Main itemNut M8");
    expect(requests).toEqual([
      JSON.stringify({ field: "id", op: "in", value: ["item-bolt", "item-nut"] }),
    ]);
  });

  it("keeps one search box in view and folds the other filters, with a count", async () => {
    const user = userEvent.setup();
    renderWithProviders(<ListView entity={ORDER} />);
    await screen.findByRole("link", { name: /ORD-0001/ });

    expect(screen.getByLabelText("Reference")).toBeVisible();
    expect(screen.queryByRole("combobox", { name: "Status" })).not.toBeInTheDocument();
    const toggle = screen.getByRole("button", { name: "Filters" });
    await user.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    await user.click(screen.getByRole("combobox", { name: "Status" }));
    await user.click(await screen.findByRole("option", { name: "Completed" }));

    await waitFor(() =>
      expect(screen.queryByRole("link", { name: /ORD-0001/ })).not.toBeInTheDocument(),
    );
    // Folded again, the filter still applies and the button says so.
    await user.click(screen.getByRole("button", { name: "Filters (1)" }));
    expect(screen.queryByRole("combobox", { name: "Status" })).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: /ORD-0002/ })).toBeInTheDocument();
  });

  it("sorts without column headers, in both directions", async () => {
    const user = userEvent.setup();
    renderWithProviders(<ListView entity={ORDER} />);
    await screen.findByRole("link", { name: /ORD-0001/ });

    await user.click(screen.getByRole("combobox", { name: "Sort by" }));
    await user.click(await screen.findByRole("option", { name: "Reference" }));
    await waitFor(() =>
      expect(screen.getAllByRole("link").map((link) => link.getAttribute("href"))).toEqual([
        `/app/${ORDER}/order-2`,
        `/app/${ORDER}/order-1`,
      ]),
    );

    await user.click(screen.getByRole("button", { name: "Ascending, switch to descending" }));
    await waitFor(() =>
      expect(screen.getAllByRole("link").map((link) => link.getAttribute("href"))).toEqual([
        `/app/${ORDER}/order-1`,
        `/app/${ORDER}/order-2`,
      ]),
    );
  });

  it("selects single cards and the whole page", async () => {
    const user = userEvent.setup();
    renderWithProviders(<ListView entity={ORDER} />);
    await screen.findByRole("link", { name: /ORD-0001/ });

    await user.click(screen.getByRole("checkbox", { name: "Select ORD-0001" }));
    expect(screen.getByText("1 selected")).toBeInTheDocument();
    const all = screen.getByRole("checkbox", { name: "Select all on this page" });
    expect(all).toHaveAttribute("aria-checked", "mixed");
    await user.click(all);
    expect(screen.getByText("2 selected")).toBeInTheDocument();
  });

  it("goes back from descending to ascending, and to the default order", async () => {
    const orders: (string | null)[] = [];
    server.use(
      http.get(`/api/v1/resource/${ORDER}`, ({ request }) => {
        orders.push(new URL(request.url).searchParams.get("order_by"));
        return HttpResponse.json({ items: orderRecords, next_cursor: null });
      }),
    );
    const user = userEvent.setup();
    renderWithProviders(<ListView entity={ORDER} />);
    await screen.findByRole("link", { name: /ORD-0001/ });
    const pick = async (name: string): Promise<void> => {
      await user.click(screen.getByRole("combobox", { name: "Sort by" }));
      await user.click(await screen.findByRole("option", { name }));
    };

    await pick("Reference");
    await user.click(await screen.findByRole("button", { name: /^Ascending/ }));
    await user.click(await screen.findByRole("button", { name: /^Descending/ }));
    await waitFor(() => expect(orders.at(-1)).toBe("reference"));
    await pick("Default order");
    await waitFor(() => expect(orders.at(-1)).toBeNull());
    expect(screen.queryByRole("button", { name: /scending/ })).not.toBeInTheDocument();
  });

  it("takes a card out of the selection again", async () => {
    const user = userEvent.setup();
    renderWithProviders(<ListView entity={ORDER} />);
    await screen.findByRole("link", { name: /ORD-0001/ });

    const box = screen.getByRole("checkbox", { name: "Select ORD-0001" });
    await user.click(box);
    await user.click(box);
    expect(box).not.toBeChecked();
    expect(screen.queryByText(/selected/)).not.toBeInTheDocument();
  });

  it("leaves empty fields off the card, and never shows the id of a link it may not read", async () => {
    const [first] = orderRecords;
    server.use(
      ...fakeBackend(ITEM, { meta: itemMeta, records: [] }),
      ...fakeBackend(ORDER, {
        meta: orderMeta,
        records: [{ ...first, reference: null, order_date: "", main_item: "item-secret" }],
      }),
    );
    renderWithProviders(<ListView entity={ORDER} />);

    await screen.findByRole("link", { name: /ORD-0001/ });
    await waitFor(() => expect(card(/ORD-0001/)).toHaveTextContent("Main itemNot available"));
    expect(card(/ORD-0001/)).not.toHaveTextContent("Reference");
    expect(card(/ORD-0001/)).not.toHaveTextContent("Order date");
  });

  it("says when titles could not be loaded", async () => {
    server.use(
      http.get(`/api/v1/resource/${ITEM}`, () => HttpResponse.json({}, { status: 500 })),
      ...fakeBackend(ITEM, { meta: itemMeta, records: [] }),
    );
    renderWithProviders(<ListView entity={ORDER} />);
    await screen.findByRole("link", { name: /ORD-0001/ });
    await waitFor(() => expect(card(/ORD-0001/)).toHaveTextContent("Main itemCould not load"));
  });

  it("colours the workflow state the way the workflow says", async () => {
    const workflow = {
      workflow: "W",
      entity: ORDER,
      state_field: "workflow_state",
      initial_state: "Rejected",
      states: [{ name: "Rejected", docstatus: 0, style: "success" }],
      transitions: [],
    } as unknown as WorkflowDefinition;
    server.use(
      ...fakeBackend(ORDER, {
        meta: { ...orderMeta, workflow },
        records: [{ ...orderRecords[0], workflow_state: "Rejected" }],
      }),
    );
    renderWithProviders(<ListView entity={ORDER} />);

    await screen.findByRole("link", { name: /ORD-0001/ });
    const { container } = render(<StatusBadge tone="success">Rejected</StatusBadge>);
    expect(within(card(/ORD-0001/)).getByText("Rejected").className).toBe(
      container.firstElementChild?.className,
    );
  });

  it("names the workflow state in the user's language", async () => {
    const workflow = {
      workflow: "W",
      state_field: "workflow_state",
      initial_state: "Rejected",
      states: [{ name: "Rejected", label: "Elutasítva", docstatus: 0 }],
      transitions: [],
    } as unknown as WorkflowDefinition;
    server.use(
      ...fakeBackend(ORDER, {
        meta: { ...orderMeta, workflow },
        records: [{ ...orderRecords[0], workflow_state: "Rejected" }],
      }),
    );
    renderWithProviders(<ListView entity={ORDER} />, { language: "hu" });

    await screen.findByRole("link", { name: /ORD-0001/ });
    expect(within(card(/ORD-0001/)).getByText("Elutasítva")).toBeInTheDocument();
    expect(screen.queryByText("Rejected")).not.toBeInTheDocument();
  });

  it("folds and counts the subtree filter of a tree", async () => {
    server.use(
      ...fakeBackend(ORDER, {
        meta: { ...orderMeta, tree: { parent: "main_item", max_depth: 4 } },
        records: orderRecords,
      }),
    );
    const user = userEvent.setup();
    renderWithProviders(<ListView entity={ORDER} />);
    await screen.findByRole("link", { name: /ORD-0001/ });

    expect(screen.queryByLabelText("Descendant of")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Filters" }));
    await user.type(screen.getByLabelText("Descendant of"), "x");
    expect(screen.getByRole("button", { name: "Filters (1)" })).toBeInTheDocument();
  });

  it("pages with Previous and Next", async () => {
    const many = Array.from({ length: 25 }, (_, index) => ({
      ...orderRecords[0],
      id: `order-${index}`,
      name: `ORD-${String(index).padStart(4, "0")}`,
    }));
    server.use(...fakeBackend(ORDER, { meta: orderMeta, records: many }));
    const user = userEvent.setup();
    renderWithProviders(<ListView entity={ORDER} />);
    await screen.findByRole("link", { name: /ORD-0000/ });

    await user.click(screen.getByRole("button", { name: "Next" }));
    expect(await screen.findByRole("link", { name: /ORD-0024/ })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Previous" }));
    expect(await screen.findByRole("link", { name: /ORD-0000/ })).toBeInTheDocument();
  });
});
