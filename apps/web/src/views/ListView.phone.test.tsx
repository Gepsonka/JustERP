import { screen, waitFor, within } from "@testing-library/react";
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
