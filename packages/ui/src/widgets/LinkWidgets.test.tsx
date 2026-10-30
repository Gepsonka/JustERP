// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import type { FieldDef } from "@justerp/engine";
import { DynamicLinkWidget } from "./DynamicLinkWidget.js";
import { LinkWidget } from "./LinkWidget.js";
import type { LinkOption } from "./LinkWidget.js";

const customers: LinkOption[] = [
  { id: "c1", label: "Acme Corp" },
  { id: "c2", label: "Globex" },
];

function def(overrides: Partial<FieldDef> = {}): FieldDef {
  return {
    name: "customer",
    type: "link",
    label: "Customer",
    options: { target: "crm.Customer" },
    ...overrides,
  };
}

describe("LinkWidget", () => {
  it("filters local options and picks with mouse and keyboard", async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(<LinkWidget def={def()} value={null} onChange={onChange} initialOptions={customers} />);
    await user.click(screen.getByRole("combobox", { name: "Customer" }));
    const box = screen.getByRole("combobox", { name: "Search Customer" });
    await user.type(box, "glob");
    expect(screen.getByRole("option", { name: "Globex" })).toBeInTheDocument();
    expect(screen.queryByRole("option", { name: "Acme Corp" })).not.toBeInTheDocument();
    await user.keyboard("{ArrowDown}{Enter}");
    expect(onChange).toHaveBeenLastCalledWith("c2");
  });

  it("searches through onSearch and clears the selection", async () => {
    const onSearch = vi.fn(async (query: string) => {
      await Promise.resolve();
      return customers.filter((c) => c.label.toLowerCase().includes(query.toLowerCase()));
    });
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(
      <LinkWidget
        def={def()}
        value="c1"
        onChange={onChange}
        initialOptions={customers}
        onSearch={onSearch}
        searchDelay={0}
      />,
    );
    expect(screen.getByRole("combobox", { name: "Customer" })).toHaveTextContent("Acme Corp");
    await user.click(screen.getByRole("button", { name: "Clear Customer" }));
    expect(onChange).toHaveBeenLastCalledWith(null);
    await user.click(screen.getByRole("combobox", { name: "Customer" }));
    const box = screen.getByRole("combobox", { name: "Search Customer" });
    await user.type(box, "acme");
    await waitFor(() => expect(onSearch).toHaveBeenCalled());
    expect(await screen.findByRole("option", { name: "Acme Corp" })).toBeInTheDocument();
  });

  it("disables and announces errors", () => {
    const onChange = vi.fn();
    render(<LinkWidget def={def()} value={null} onChange={onChange} error="Unknown" disabled />);
    expect(screen.getByRole("combobox", { name: "Customer" })).toBeDisabled();
    expect(screen.getByRole("alert")).toHaveTextContent("Unknown");
  });
});

describe("DynamicLinkWidget", () => {
  const targets = [
    { key: "crm.Customer", label: "Customer" },
    { key: "crm.Supplier", label: "Supplier" },
  ];

  it("switches entity, searches within it and writes back target plus id", async () => {
    const onSearchTarget = vi.fn(async (target: string) => {
      await Promise.resolve();
      return target === "crm.Customer" ? customers : [{ id: "s1", label: "Initech" }];
    });
    const onChange = vi.fn();
    const user = userEvent.setup();
    function Harness() {
      const [value, setValue] = useState<unknown>(null);
      return (
        <DynamicLinkWidget
          def={{ name: "party", type: "dynamic_link", label: "Party" }}
          value={value}
          onChange={(next) => {
            onChange(next);
            setValue(next);
          }}
          targets={targets}
          onSearchTarget={onSearchTarget}
          searchDelay={0}
        />
      );
    }
    render(<Harness />);
    await user.click(screen.getByRole("combobox", { name: "Entity for Party" }));
    await user.click(await screen.findByRole("option", { name: "Supplier" }));
    expect(onChange).toHaveBeenLastCalledWith({ target: "crm.Supplier", id: "" });
    await user.click(screen.getByRole("combobox", { name: "Party" }));
    const box = screen.getByRole("combobox", { name: "Search Party" });
    await user.type(box, "ini");
    await waitFor(() =>
      expect(onSearchTarget).toHaveBeenCalledWith(
        "crm.Supplier",
        expect.any(String),
        expect.any(AbortSignal),
      ),
    );
    await user.click(await screen.findByRole("option", { name: "Initech" }));
    expect(onChange).toHaveBeenLastCalledWith({ target: "crm.Supplier", id: "s1" });
  });

  it("announces errors and disables both controls when locked", () => {
    const onChange = vi.fn();
    render(
      <DynamicLinkWidget
        def={{ name: "party", type: "dynamic_link", label: "Party" }}
        value={null}
        onChange={onChange}
        targets={targets}
        error="Pick one"
        disabled
      />,
    );
    expect(screen.getByLabelText("Entity for Party")).toBeDisabled();
    expect(screen.getByRole("combobox", { name: "Party" })).toBeDisabled();
    expect(screen.getByRole("alert")).toHaveTextContent("Pick one");
  });
});
