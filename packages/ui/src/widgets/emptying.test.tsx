// @vitest-environment jsdom
/** Whoever may fill an optional field can empty it again, whatever its type (#449). */
import "@testing-library/jest-dom/vitest";
import { type FieldDef, FrontendRegistry, type WidgetProps } from "@justerp/engine";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent, { type UserEvent } from "@testing-library/user-event";
import { type ComponentType, type JSX, useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { registerDefaultWidgets } from "./defaults.js";
import { TableWidget } from "./TableWidget.js";

const registry = new FrontendRegistry();
const register = vi.spyOn(registry, "registerTypeDefault");
registerDefaultWidgets(registry);
const EVERY_TYPE = register.mock.calls.map(([type]) => type);

// Radix asks for these when its list opens; jsdom has neither.
beforeEach(() => {
  Element.prototype.hasPointerCapture = vi.fn(() => false);
  Element.prototype.scrollIntoView = vi.fn();
});

const CHOICES = { choices: ["Open", "Closed"] };

function definition(type: string, more: Partial<FieldDef> = {}): FieldDef {
  return { name: "f", type, label: "Field", ...more };
}

/** Keeps the value like a form does; returns the last one. */
function show(def: FieldDef, initial: unknown): { value: () => unknown } {
  const Widget = registry.resolveWidget("t.E", "f", def.type) as ComponentType<WidgetProps>;
  let last = initial;
  function Form(): JSX.Element {
    const [value, setValue] = useState(initial);
    return (
      <Widget
        def={def}
        value={value}
        onChange={(next: unknown) => {
          last = next;
          setValue(next);
        }}
      />
    );
  }
  render(<Form />);
  return { value: () => last };
}

const control = (): HTMLElement => screen.getByLabelText(/^Field/);

async function deleteText(user: UserEvent): Promise<void> {
  await user.clear(control());
}

async function clickClear(user: UserEvent): Promise<void> {
  await user.click(screen.getByRole("button", { name: "Clear Field" }));
}

async function tabToClear(user: UserEvent): Promise<void> {
  screen.getByRole("button", { name: "Clear Field" }).focus();
  await user.keyboard("{Enter}");
}

async function backspaceOnBox(user: UserEvent): Promise<void> {
  control().focus();
  await user.keyboard("{Backspace}");
}

async function pickNoValue(user: UserEvent): Promise<void> {
  await user.click(control());
  await user.click(await screen.findByRole("option", { name: "No value" }));
}

type Way = (user: UserEvent) => Promise<void>;

/** Per type: a value, and how to empty it by mouse and by keyboard. */
const WAYS: Record<string, { value: unknown; mouse: Way; keyboard: Way; def?: Partial<FieldDef> }> =
  {
    ...Object.fromEntries(
      ["data", "text", "long_text", "rich_text"].map((type) => [
        type,
        { value: "some text", mouse: deleteText, keyboard: deleteText },
      ]),
    ),
    ...Object.fromEntries(
      ["int", "decimal", "currency", "percent", "quantity"].map((type) => [
        type,
        { value: type === "int" ? 7 : "7.5", mouse: deleteText, keyboard: deleteText },
      ]),
    ),
    date: { value: "2026-03-04", mouse: clickClear, keyboard: backspaceOnBox },
    datetime: { value: "2026-03-04T10:15", mouse: clickClear, keyboard: tabToClear },
    time: { value: "10:15", mouse: clickClear, keyboard: tabToClear },
    select: {
      value: "Open",
      mouse: pickNoValue,
      keyboard: backspaceOnBox,
      def: { options: CHOICES },
    },
    link: { value: "id-1", mouse: clickClear, keyboard: backspaceOnBox },
    dynamic_link: {
      value: { target: "t.Other", id: "id-1" },
      mouse: clickClear,
      keyboard: backspaceOnBox,
      def: { options: { targets: ["t.Other"] } },
    },
    json: { value: { a: 1 }, mouse: deleteText, keyboard: deleteText },
  };

/**
 * `check` is never empty; the others are lists whose items have a control of
 * their own, covered by the tests of their widgets.
 */
const OTHERS = ["check", "multi_select", "attachment", "image", "table"];

describe("emptying a field", () => {
  it("is described for every type a person can fill", () => {
    const every = EVERY_TYPE.filter((type) => type !== "computed");
    expect([...Object.keys(WAYS), ...OTHERS].sort()).toEqual([...every].sort());
  });

  for (const [type, { value, def, ...ways }] of Object.entries(WAYS)) {
    it.each(Object.entries(ways))(`${type}: by %s`, async (_name, empty) => {
      const field = show(definition(type, def), value);
      await empty(userEvent.setup());
      expect(field.value()).toBeNull();
      expect(screen.queryByRole("button", { name: "Clear Field" })).not.toBeInTheDocument();
    });
  }

  const NEEDED: Partial<FieldDef>[] = [{ required: true }, { needs_value: true }];
  it.each(
    NEEDED.flatMap((need) =>
      ["date", "datetime", "time", "select"].map((type) => ({ type, need })),
    ),
  )("a $type with $need offers no way to empty it", async ({ type, need }) => {
    const { value, def } = WAYS[type] ?? { value: null };
    const field = show(definition(type, { ...def, ...need }), value);
    expect(screen.getByText("Field", { selector: "label" })).toHaveTextContent("Field *");
    const user = userEvent.setup();
    expect(screen.queryByRole("button", { name: "Clear Field" })).not.toBeInTheDocument();
    if (type === "date" || type === "select") await backspaceOnBox(user);
    expect(field.value()).toBe(value);
    if (type !== "select") return;
    await user.click(control());
    await screen.findByRole("option", { name: "Closed" });
    expect(screen.queryByRole("option", { name: "No value" })).not.toBeInTheDocument();
  });

  it("a checkbox carries no mark: it always has a value", () => {
    show(definition("check", { needs_value: true }), true);
    expect(screen.queryByText("*")).not.toBeInTheDocument();
  });

  it.each(["date", "datetime", "time"])("the focus stays with a cleared %s", async (type) => {
    show(definition(type), WAYS[type]?.value);
    await clickClear(userEvent.setup());
    await waitFor(() => expect(control()).toHaveFocus());
  });

  it("a half-deleted date does not stay on the screen", () => {
    show(definition("datetime"), "2026-03-04T10:15");
    const input = control() as HTMLInputElement;
    const write = vi.spyOn(input, "value", "set");
    Object.defineProperty(input, "validity", { value: { badInput: true } });
    fireEvent.blur(input);
    expect(write).toHaveBeenCalledWith("");
  });
});

describe("emptying a cell of a grid", () => {
  it("a select cell has no value again, by mouse and by keyboard", async () => {
    const onChange = vi.fn();
    const def = definition("table", {
      options: { fields: [{ name: "state", type: "select", label: "State", options: CHOICES }] },
    });
    const user = userEvent.setup();
    render(<TableWidget def={def} value={[{ id: "r1", state: "Open" }]} onChange={onChange} />);
    const cell = screen.getByRole("combobox", { name: /State/ });
    await user.click(cell);
    await user.click(await screen.findByRole("option", { name: "No value" }));
    expect(onChange).toHaveBeenLastCalledWith([{ id: "r1", state: null }]);
    onChange.mockClear();
    cell.focus();
    await user.keyboard("{Delete}");
    expect(onChange).toHaveBeenLastCalledWith([{ id: "r1", state: null }]);
  });

  it("a cell that needs a value cannot be emptied, and its column says so", async () => {
    const onChange = vi.fn();
    const state: FieldDef = { name: "state", type: "select", label: "State", options: CHOICES };
    const def = definition("table", { options: { fields: [{ ...state, needs_value: true }] } });
    render(<TableWidget def={def} value={[{ id: "r1", state: "Open" }]} onChange={onChange} />);
    expect(screen.getByRole("columnheader", { name: /State/ })).toHaveTextContent("State *");
    screen.getByRole("combobox", { name: /State/ }).focus();
    await userEvent.setup().keyboard("{Delete}");
    expect(onChange).not.toHaveBeenCalled();
  });
});
