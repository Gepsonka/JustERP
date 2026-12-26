/** The account that is booked is the one the field shows (#414). */
import { I18nProvider } from "@justerp/engine";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent, { type UserEvent } from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { RegisterPaymentButton } from "../src/RegisterPaymentButton.js";
// Side-effect import: registers the real module catalog loaders.
import "../src/index.js";

const ACCOUNTS = [
  { id: "acc-cash", account_name: "Cash in Hand", account_code: "1100" },
  { id: "acc-bank", account_name: "Current Account", account_code: "1200" },
  { id: "acc-card", account_name: "Card Account", account_code: "1300" },
];

let booked: unknown[];
/** While set, searches wait for it. */
let held: Promise<void> | null;
let answer: () => void;

function hold(): void {
  held = new Promise((resolve) => {
    answer = resolve;
  });
}

async function respond(url: string, init?: RequestInit): Promise<unknown> {
  const { pathname, searchParams } = new URL(url, "http://localhost");
  if (pathname.endsWith("/register-payment")) {
    const input = JSON.parse(init?.body as string) as Record<string, unknown>;
    booked.push(input.payment_account);
    return { payment: { id: "pay-1", name: "PAY-1", version: 1, docstatus: 1 }, invoice: {} };
  }
  if (pathname.endsWith("/accounting.Account/search")) {
    await held;
    const text = (searchParams.get("q") ?? "").toLowerCase();
    return {
      items: ACCOUNTS.filter((account) => account.account_name.toLowerCase().includes(text)),
    };
  }
  return ACCOUNTS.find(({ id }) => pathname.endsWith(id)) ?? {};
}

beforeEach(async () => {
  booked = [];
  held = null;
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) =>
    Response.json(await respond(url, init)),
  );
  render(
    <MemoryRouter>
      <I18nProvider initialLanguage="en">
        <RegisterPaymentButton
          entity="invoicing.SalesInvoice"
          documentId="inv-1"
          doc={{ currency_code: "USD", outstanding_amount: "100.00" }}
          docstatus={1}
        />
      </I18nProvider>
    </MemoryRouter>,
  );
  await userEvent.click(await screen.findByText("Register payment"));
});

afterEach(() => {
  vi.unstubAllGlobals();
});

const account = (): HTMLElement => screen.getByRole("combobox", { name: "Payment account" });
const record = (): HTMLElement => screen.getByRole("button", { name: "Record payment" });

async function typeAccount(user: UserEvent, text: string): Promise<void> {
  act(() => account().focus());
  await user.keyboard(`${text}{Tab}`);
}

async function pickCash(user: UserEvent): Promise<void> {
  await typeAccount(user, "cash");
  await waitFor(() => expect(account()).toHaveTextContent("Cash in Hand"));
  await waitFor(() => expect(account()).not.toHaveAttribute("aria-busy"));
}

it("waits for the account that was typed last", async () => {
  const user = userEvent.setup();
  await pickCash(user);
  hold();
  await typeAccount(user, "current");
  await user.click(record());
  expect(record()).toBeDisabled();
  expect(booked).toEqual([]);
  answer();
  await waitFor(() => expect(booked).toEqual(["acc-bank"]));
});

it.each([
  // Kernel texts are not loaded here, so their keys show.
  ["several accounts", "account", "ui.link.pending_several"],
  ["no account", "zzz", "ui.link.pending_none"],
])("books nothing for a name that means %s", async (_, text, message) => {
  const user = userEvent.setup();
  await pickCash(user);
  hold();
  await typeAccount(user, text);
  await user.click(record());
  answer();
  expect(await screen.findByRole("alert")).toHaveTextContent(message);
  // And pressed once more, with the message on the screen.
  await waitFor(() => expect(record()).toBeEnabled());
  await user.click(record());
  expect(booked).toEqual([]);
  // The right one goes out, and alone.
  await typeAccount(user, "{Backspace}");
  await pickCash(user);
  await user.click(record());
  await waitFor(() => expect(booked).toEqual(["acc-cash"]));
});

it.each([
  ["click", "[MouseLeft]"],
  ["tap", "[TouchA]"],
])("a %s from the open list books no account that nobody chose", async (_, keys) => {
  const user = userEvent.setup();
  act(() => account().focus());
  await user.keyboard("account");
  expect(await screen.findAllByRole("option")).toHaveLength(2);
  await user.pointer({ keys, target: record() });
  expect(await screen.findByRole("alert")).toHaveTextContent("ui.link.pending_several");
  await waitFor(() => expect(record()).toBeEnabled());
  expect(account()).toHaveTextContent("account");
  expect(booked).toEqual([]);
});

it("a tap from the open search waits for the account, too", async () => {
  const user = userEvent.setup();
  await pickCash(user);
  hold();
  act(() => account().focus());
  await user.keyboard("current");
  await user.pointer({ keys: "[TouchA]", target: record() });
  expect(record()).toBeDisabled();
  expect(booked).toEqual([]);
  answer();
  await waitFor(() => expect(booked).toEqual(["acc-bank"]));
});

it("books nothing when the dialog is closed while it waits", async () => {
  const user = userEvent.setup();
  await pickCash(user);
  hold();
  await typeAccount(user, "current");
  await user.click(record());
  await user.click(screen.getByRole("button", { name: "Cancel" }));
  answer();
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve));
  });
  expect(booked).toEqual([]);
});
