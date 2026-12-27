// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import type { FieldDef, WidgetProps } from "@justerp/engine";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { CheckWidget } from "./CheckWidget.js";
import { DataWidget } from "./DataWidget.js";
import { TableWidget } from "./TableWidget.js";

const HELP = "As printed on the card.";
const field = (more: Partial<FieldDef>): FieldDef => ({
  name: "code",
  type: "data",
  label: "Code",
  ...more,
});

function widget(Widget: (props: WidgetProps) => React.JSX.Element, def: FieldDef, error?: string) {
  return render(<Widget def={def} value={null} onChange={vi.fn()} error={error} />);
}

describe("help text under a field", () => {
  it.each([
    ["a text input", DataWidget, "textbox", "data"],
    ["a checkbox", CheckWidget, "checkbox", "check"],
  ] as const)("describes %s together with the error", (_name, Widget, role, type) => {
    widget(Widget, field({ type, options: { help: HELP } }), "Too short");

    expect(screen.getByRole(role)).toHaveAccessibleDescription(`${HELP} Too short`);
    expect(screen.getByText(HELP)).toBeVisible();
  });

  it("is plain text that keeps its lines and breaks long words", () => {
    const help = `<b>bold</b>\n${"x".repeat(200)}`;
    const { container } = widget(DataWidget, field({ options: { help } }));

    const shown = container.querySelector("p");
    expect(shown?.textContent).toBe(help);
    expect(shown?.querySelector("b")).toBeNull();
    expect(shown).toHaveClass("whitespace-pre-line", "[overflow-wrap:anywhere]");
  });

  it("adds nothing when there is none", () => {
    widget(DataWidget, field({ options: { help: "" } }));

    expect(screen.getByRole("textbox")).not.toHaveAttribute("aria-describedby");
  });
});

describe("help text of a grid column", () => {
  const COLUMNS = [
    field({ options: { help: HELP } }),
    field({ name: "note", label: "Note" }),
    field({ name: "done", label: "Done", type: "check", options: { help: "Tick it." } }),
  ];
  const lines = field({
    name: "lines",
    type: "table",
    label: "Lines",
    options: { fields: COLUMNS },
  });

  function grid(rowErrors?: Record<string, string>[]) {
    render(
      <TableWidget
        def={lines}
        value={[{ code: "a" }]}
        onChange={vi.fn()}
        {...(rowErrors === undefined ? {} : { rowErrors })}
      />,
    );
  }

  it("stays out of the heading until it is asked for", async () => {
    const user = userEvent.setup();
    grid();
    const heading = screen.getByRole("columnheader", { name: "Code" });
    expect(within(heading).getByText(HELP)).not.toBeVisible();
    const title = within(heading).getByRole("button", { name: "Code" });
    expect(title).toHaveAccessibleDescription(HELP);

    await user.click(title);

    expect(screen.getByRole("dialog", { name: "Code" })).toHaveTextContent(HELP);
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(title).toHaveFocus();
  });

  it("leaves the heading of a column without one as text", () => {
    grid();

    const heading = screen.getByRole("columnheader", { name: "Note" });
    expect(within(heading).queryByRole("button")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Note row 1")).not.toHaveAttribute("aria-describedby");
  });

  it("describes every cell of the column", () => {
    grid();

    expect(screen.getByLabelText("Code row 1")).toHaveAccessibleDescription(HELP);
    expect(screen.getByLabelText("Done row 1")).toHaveAccessibleDescription("Tick it.");
  });

  it("describes a cell together with what is wrong with it", () => {
    grid([{ code: "Too short" }]);

    expect(screen.getByLabelText("Code row 1")).toHaveAccessibleDescription(
      new RegExp(`^${HELP.replace(".", "\\.")} .*Too short`),
    );
  });
});
