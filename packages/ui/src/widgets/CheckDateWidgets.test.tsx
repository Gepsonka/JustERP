// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import type { FieldDef } from "@justerp/engine";
import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { CheckWidget } from "./CheckWidget.js";
import { DateTimeWidget, DateWidget, TimeWidget } from "./DateWidgets.js";
import { formatFieldValue } from "./field-display.js";

function def(overrides: Partial<FieldDef> = {}): FieldDef {
  return { name: "flag", type: "check", label: "Flag", ...overrides };
}

describe("CheckWidget", () => {
  it("toggles a checkbox on click", async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(<CheckWidget def={def()} value={false} onChange={onChange} />);
    await user.click(screen.getByLabelText("Flag"));
    expect(onChange).toHaveBeenLastCalledWith(true);
  });

  it("renders a switch when options.variant is switch", () => {
    const onChange = vi.fn();
    render(<CheckWidget def={def({ options: { variant: "switch" } })} value onChange={onChange} />);
    const control = screen.getByLabelText("Flag");
    expect(control).toHaveAttribute("role", "switch");
    expect(control).toBeChecked();
  });

  it("disables and announces errors", () => {
    const onChange = vi.fn();
    render(
      <CheckWidget def={def()} value={false} onChange={onChange} error="Must accept" disabled />,
    );
    expect(screen.getByLabelText("Flag")).toBeDisabled();
    expect(screen.getByRole("alert")).toHaveTextContent("Must accept");
  });
});

describe("DateWidget", () => {
  it("picks with the keyboard, in another month too", async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(<DateWidget def={dateDef()} value="2025-02-01" onChange={onChange} />);
    await user.tab();
    await user.keyboard("{Enter}");
    await screen.findByRole("grid");
    await user.keyboard("{ArrowLeft}{Enter}");
    expect(onChange).toHaveBeenLastCalledWith("2025-01-31");
    expect(screen.queryByRole("grid")).not.toBeInTheDocument();
  });

  function dateDef(overrides: Partial<FieldDef> = {}): FieldDef {
    return { name: "day", type: "date", label: "Day", ...overrides };
  }

  it("writes back the picked date", async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(<DateWidget def={dateDef()} value="2025-02-01" onChange={onChange} />);
    await user.click(screen.getByRole("button", { name: "Day" }));
    await user.click(await screen.findByRole("button", { name: "Friday, February 14th, 2025" }));
    expect(onChange).toHaveBeenLastCalledWith("2025-02-14");
  });

  it.each([
    ["en", ["12/", "20/", "2026"]],
    ["hu", ["2026. 12. 20."]],
    ["de", ["20.", "12.", "2026"]],
  ])("breaks the date between its numbers only (%s)", (locale, parts) => {
    render(<DateWidget def={dateDef()} value="2026-12-20" onChange={vi.fn()} locale={locale} />);
    const button = screen.getByRole("button", { name: "Day" });
    const text = button.querySelector("span")!;
    const lines = text.innerHTML.split("<wbr>").map((part) => part.trim());
    // Hungarian has spaces, where a line may end anyway.
    expect(locale === "hu" ? [lines.join(" ")] : lines).toEqual(parts);
  });

  it("shows a locale date when locked", () => {
    const onChange = vi.fn();
    render(<DateWidget def={dateDef()} value="2025-02-14" onChange={onChange} readOnly />);
    // Locked dates render as text: no input, so nothing to disable.
    expect(screen.getByLabelText("Day")).toHaveTextContent(/2025/);
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  });

  it("disables the picker and announces errors", () => {
    const onChange = vi.fn();
    render(
      <DateWidget
        def={dateDef()}
        value="2025-02-14"
        onChange={onChange}
        error="Past date"
        disabled
      />,
    );
    expect(screen.getByLabelText("Day")).toBeDisabled();
    expect(screen.getByRole("alert")).toHaveTextContent("Past date");
  });
});

describe("DateTimeWidget", () => {
  beforeEach(() => vi.stubEnv("TZ", "Europe/Budapest"));
  afterEach(() => vi.unstubAllEnvs());
  const at: FieldDef = { name: "at", type: "datetime", label: "At" };

  it("shows local time and writes back the moment", () => {
    const onChange = vi.fn();
    render(<DateTimeWidget def={at} value="2025-01-01T10:00:00+00:00" onChange={onChange} />);
    expect(screen.getByLabelText("At")).toHaveValue("2025-01-01T11:00");
    expect(onChange).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText("At"), { target: { value: "2025-07-01T09:30" } });
    expect(onChange).toHaveBeenLastCalledWith("2025-07-01T07:30:00+00:00");
    fireEvent.change(screen.getByLabelText("At"), { target: { value: "" } });
    expect(onChange).toHaveBeenLastCalledWith(null);
  });

  it("shows the seconds a value has, and keeps their place while they change", () => {
    const { rerender } = render(
      <DateTimeWidget def={at} value="2025-01-01T10:00:30.123456+00:00" onChange={vi.fn()} />,
    );
    expect(screen.getByLabelText<HTMLInputElement>("At").value).toMatch(/^2025-01-01T11:00:30/);
    expect(screen.getByLabelText("At")).toHaveAttribute("step", "1");
    rerender(<DateTimeWidget def={at} value="2025-01-01T10:00:00+00:00" onChange={vi.fn()} />);
    expect(screen.getByLabelText("At")).toHaveAttribute("step", "1");
  });

  it("keeps what is typed on the day summer time leaves an hour out", async () => {
    function Field() {
      const [value, setValue] = useState<unknown>("2026-03-29T10:15:00+00:00");
      return (
        <>
          <DateTimeWidget def={at} value={value} onChange={setValue} />
          <output data-testid="stored">{String(value)}</output>
          <button onClick={() => setValue("2026-03-29T10:15:00+00:00")}>Discard</button>
        </>
      );
    }
    render(<Field />);
    const box = screen.getByLabelText("At");
    const type = (time: string) =>
      fireEvent.change(box, { target: { value: `2026-03-29T${time}` } });
    box.focus();
    // "2", "20": the hour of 20:15 on its way through one that does not exist.
    type("02:15");
    expect(box).toHaveValue("2026-03-29T02:15");
    type("20:15");
    expect(screen.getByTestId("stored")).toHaveTextContent("2026-03-29T18:15:00+00:00");

    type("02:15");
    fireEvent.blur(box);
    expect(box).toHaveValue("2026-03-29T03:15");
    expect(screen.getByTestId("stored")).toHaveTextContent("2026-03-29T01:15:00+00:00");

    type("02:30");
    fireEvent.click(screen.getByRole("button", { name: "Discard" }));
    expect(box).toHaveValue("2026-03-29T12:15");
  });

  it("shows the same time where it cannot be changed", () => {
    const value = "2025-07-01T07:30:00+00:00";
    render(<DateTimeWidget def={at} value={value} onChange={vi.fn()} readOnly locale="en" />);
    expect(screen.getByLabelText("At")).toHaveTextContent("07/01/2025, 09:30 AM");
    expect(formatFieldValue(at, value, { locale: "en", yes: "", no: "" })).toBe(
      "07/01/2025, 09:30 AM",
    );
  });
});

describe("TimeWidget", () => {
  it("writes back the picked time and surfaces errors", () => {
    const onChange = vi.fn();
    render(
      <TimeWidget
        def={{ name: "slot", type: "time", label: "Slot" }}
        value="09:00"
        onChange={onChange}
        error="Closed"
      />,
    );
    fireEvent.change(screen.getByLabelText("Slot"), { target: { value: "10:30" } });
    expect(onChange).toHaveBeenLastCalledWith("10:30");
    expect(screen.getByRole("alert")).toHaveTextContent("Closed");
  });
});
