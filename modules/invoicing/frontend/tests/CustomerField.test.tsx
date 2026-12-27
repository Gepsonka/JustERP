// @vitest-environment justerp-jsdom
import "@testing-library/jest-dom/vitest";
import { I18nProvider, type FieldDef } from "@justerp/engine";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState, type JSX } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { CustomerField } from "../src/CustomerField.js";
import "../src/index.js";

const def: FieldDef = { name: "customer_id", type: "data", label: "Customer id" };
const DETAILS = {
  a1: { customer: "Alfa", tax_number: "TAX-A", party_city: "Alfa city" },
  b1: { customer: "Beta", tax_number: "TAX-B", party_city: null },
};
const ADDRESS = {
  party_address_line1: null,
  party_address_line2: null,
  party_postal_code: null,
  party_address_country: null,
};

/** Answers by the end of the path; a promise answers when the test lets it. */
function stubApi(answers: Record<string, unknown>): void {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      const key = Object.keys(answers).find((part) => url.includes(part));
      const body = key === undefined ? undefined : await answers[key];
      return new Response(JSON.stringify(body ?? {}), {
        status: body === undefined ? 404 : 200,
        headers: { "Content-Type": "application/json" },
      });
    }),
  );
}

const API = {
  "/meta/crm.Customer": { caller_rights: { read: true } },
  "/crm.Customer/search": {
    items: [
      { id: "a1", customer_name: "Alfa", name: "CUST-1" },
      { id: "b1", customer_name: "Beta", name: "CUST-2" },
    ],
  },
  "/customers/a1/billing-details": { ...ADDRESS, ...DETAILS.a1 },
  "/customers/b1/billing-details": { ...ADDRESS, ...DETAILS.b1 },
};

/** What the form around the field holds now. */
function form(): Record<string, unknown> {
  return JSON.parse(screen.getByTestId("values").textContent) as Record<string, unknown>;
}

function Form({ initial }: { initial: Record<string, unknown> }): JSX.Element {
  const [values, setValues] = useState(initial);
  const write = (field: string, value: unknown): void =>
    setValues((current) => ({ ...current, [field]: value }));
  return (
    <I18nProvider initialLanguage="en">
      <CustomerField
        def={def}
        value={values.customer_id ?? null}
        onChange={(value) => write("customer_id", value)}
        setFormValue={write}
        formValues={values}
      />
      <output data-testid="values">{JSON.stringify(values)}</output>
    </I18nProvider>
  );
}

async function pick(name: string): Promise<void> {
  const user = userEvent.setup();
  await user.click(await screen.findByRole("combobox"));
  await user.keyboard(name);
  await user.click(await screen.findByRole("option", { name: new RegExp(name) }));
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("CustomerField", () => {
  it("fills in the name, address and tax number of the customer", async () => {
    stubApi(API);
    render(<Form initial={{}} />);

    await pick("Alfa");

    await waitFor(() => expect(form()).toMatchObject({ customer_id: "a1", ...DETAILS.a1 }));
  });

  it("takes the details of the customer before away at once", async () => {
    let answer: (value: unknown) => void = () => undefined;
    const slow = new Promise((resolve) => {
      answer = resolve;
    });
    stubApi({ ...API, "/customers/b1/billing-details": slow });
    render(<Form initial={{ customer_id: "a1", ...DETAILS.a1, party_postal_code: "1111" }} />);

    await pick("Beta");

    const cleared = { customer: "Beta", tax_number: null, party_city: null };
    await waitFor(() => expect(form()).toMatchObject({ customer_id: "b1", ...cleared }));
    expect(form().party_postal_code).toBeNull();
    answer({ ...ADDRESS, ...DETAILS.b1 });
    await waitFor(() => expect(form().tax_number).toBe("TAX-B"));
  });

  it("ignores the answer for a customer who is not the chosen one any more", async () => {
    let answer: (value: unknown) => void = () => undefined;
    const slow = new Promise((resolve) => {
      answer = resolve;
    });
    stubApi({ ...API, "/customers/b1/billing-details": slow });
    render(<Form initial={{}} />);

    await pick("Beta");
    await waitFor(() => expect(form().customer_id).toBe("b1"));
    await pick("Alfa");
    await waitFor(() => expect(form().tax_number).toBe("TAX-A"));
    answer({ ...ADDRESS, ...DETAILS.b1 });
    await new Promise((resolve) => setTimeout(resolve, 50));

    expect(form()).toMatchObject({ customer_id: "a1", ...DETAILS.a1 });
  });

  it("leaves the tax number out where it decides the tax", async () => {
    stubApi(API);
    render(<Form initial={{ party_country: "DE" }} />);

    await pick("Alfa");

    await waitFor(() => expect(form().party_city).toBe("Alfa city"));
    expect(form().tax_number).toBeNull();
  });

  it("is not there for somebody who may not read customers", async () => {
    stubApi({});
    render(<Form initial={{}} />);

    await waitFor(() => expect(fetch).toHaveBeenCalled());
    expect(screen.queryByRole("combobox")).not.toBeInTheDocument();
  });

  it("lets them take off a record they cannot read", async () => {
    stubApi({});
    render(<Form initial={{ customer_id: "a1", customer: "Alfa" }} />);

    await userEvent.click(await screen.findByRole("button", { name: /clear/i }));

    expect(form()).toMatchObject({ customer_id: null, customer: "Alfa" });
  });
});
