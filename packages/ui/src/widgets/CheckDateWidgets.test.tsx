// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { setTimeZone, type FieldDef } from "@justerp/engine";
import { act, fireEvent, render, screen } from "@testing-library/react";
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
    expect(screen.getByLabelText("Day")).toHaveDisplayValue(/2025/);
    expect(screen.getByLabelText("Day")).toHaveAttribute("readonly");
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

  it("goes by the zone of the person, also when it is found while the form is open", () => {
    const onChange = vi.fn();
    render(<DateTimeWidget def={at} value="2025-01-01T10:00:00+00:00" onChange={onChange} />);
    act(() => setTimeZone("Asia/Kolkata"));
    try {
      expect(screen.getByLabelText("At")).toHaveValue("2025-01-01T15:30");
      expect(onChange).not.toHaveBeenCalled();
      fireEvent.change(screen.getByLabelText("At"), { target: { value: "2025-07-01T09:30" } });
      expect(onChange).toHaveBeenLastCalledWith("2025-07-01T04:00:00+00:00");
    } finally {
      act(() => setTimeZone(null));
    }
  });

  it("says what a clock change does to the time", () => {
    function Field() {
      const [value, setValue] = useState<unknown>(null);
      return <DateTimeWidget def={at} value={value} onChange={setValue} />;
    }
    render(<Field />);
    const box = screen.getByLabelText("At");
    const note = screen.getByRole("status");
    expect(note).toBeEmptyDOMElement();
    fireEvent.change(box, { target: { value: "2026-03-29T02:30" } });
    const skipped = "The clocks go forward on this day and skip 02:30. It becomes 03:30.";
    expect(note).toHaveTextContent(skipped);
    expect(box).toHaveAccessibleDescription(skipped);
    // The box now shows the other time: the reason must still be there.
    fireEvent.blur(box);
    expect(box).toHaveValue("2026-03-29T03:30");
    expect(note).toHaveTextContent(skipped);
    fireEvent.change(box, { target: { value: "2026-10-25T02:30" } });
    expect(note).toHaveTextContent(
      "The clocks go back on this day, so 02:30 comes twice. This is the one at UTC+2.",
    );
    fireEvent.change(box, { target: { value: "2026-10-25T03:30" } });
    expect(note).toBeEmptyDOMElement();
    // From after the change back into the doubled hour: the second one.
    fireEvent.change(box, { target: { value: "2026-10-25T02:30" } });
    expect(note).toHaveTextContent("This is the one at UTC+1.");
  });

  it("tells the two times of a doubled hour apart where they are only shown", () => {
    const shown = (value: string) => formatFieldValue(at, value, { locale: "hu", yes: "", no: "" });
    expect(shown("2026-10-25T00:30:00Z")).toBe("2026. 10. 25. 02:30 (UTC+2)");
    expect(shown("2026-10-25T01:30:00Z")).toBe("2026. 10. 25. 02:30 (UTC+1)");
  });

  it("shows the same time where it cannot be changed", () => {
    const value = "2025-07-01T07:30:00+00:00";
    render(<DateTimeWidget def={at} value={value} onChange={vi.fn()} readOnly locale="en" />);
    expect(screen.getByLabelText("At")).toHaveValue("07/01/2025, 09:30 AM");
    expect(formatFieldValue(at, value, { locale: "en", yes: "", no: "" })).toBe(
      "07/01/2025, 09:30 AM",
    );
  });
});

/** The mistakes of this kind show only where the device is elsewhere (review of #609). */
describe.each(["Asia/Kolkata", "America/New_York", "UTC", "Africa/Cairo", "Europe/Budapest"])(
  "a person of Budapest with a device in %s",
  (device) => {
    beforeEach(() => {
      vi.stubEnv("TZ", device);
      setTimeZone("Europe/Budapest");
    });
    afterEach(() => {
      vi.unstubAllEnvs();
      setTimeZone(null);
    });
    const at: FieldDef = { name: "at", type: "datetime", label: "At" };

    function Field({ start }: { start: unknown }) {
      const [value, setValue] = useState(start);
      return (
        <>
          <DateTimeWidget def={at} value={value} onChange={setValue} />
          <output data-testid="stored">{String(value)}</output>
        </>
      );
    }
    const box = () => screen.getByLabelText("At");
    const type = (value: string) => fireEvent.change(box(), { target: { value } });
    const stored = () => screen.getByTestId("stored").textContent;

    it("keeps the box as it is while a year is typed", () => {
      render(<Field start="2026-03-15T13:30:00+00:00" />);
      for (const year of ["0002", "0020", "0202", "2027"]) {
        type(`${year}-03-15T14:30`);
        expect(box()).toHaveValue(`${year}-03-15T14:30`);
        // With seconds in the box, Chrome forgets the digits typed so far.
        expect(box()).not.toHaveAttribute("step");
      }
      expect(stored()).toBe("2027-03-15T13:30:00+00:00");
    });

    it("takes the first of a doubled hour when it comes from another day", () => {
      render(<Field start="2026-01-15T01:30:00+00:00" />);
      type("2026-10-25T02:30");
      expect(stored()).toBe("2026-10-25T00:30:00+00:00");
    });

    it("stays in the second of a doubled hour while the minutes are typed again", () => {
      render(<Field start="2026-10-25T01:30:00+00:00" />);
      expect(box()).toHaveValue("2026-10-25T02:30");
      type("");
      expect(stored()).toBe("null");
      type("2026-10-25T02:05");
      type("2026-10-25T02:50");
      expect(stored()).toBe("2026-10-25T01:50:00+00:00");
    });

    it("forgets the time that the person cleared", async () => {
      render(<Field start="2026-10-25T01:30:00+00:00" />);
      await userEvent.click(screen.getByRole("button", { name: /At/ }));
      expect(stored()).toBe("null");
      type("2026-10-25T02:50");
      expect(stored()).toBe("2026-10-25T00:50:00+00:00");
    });

    it("shows and picks the same day in the calendar", async () => {
      const onChange = vi.fn();
      const day: FieldDef = { name: "day", type: "date", label: "Day" };
      // Cairo has no midnight on this day.
      render(<DateWidget def={day} value="2026-04-24" onChange={onChange} locale="en" />);
      const button = screen.getByLabelText("Day");
      expect(button).toHaveTextContent("04/24/2026");
      await userEvent.click(button);
      expect(document.querySelector("[data-selected]")).toHaveAttribute("data-day", "2026-04-24");
      const next = document.querySelector("[data-day='2026-04-25'] button");
      if (next === null) throw new Error("the calendar has no 25 April");
      await userEvent.click(next);
      expect(onChange).toHaveBeenLastCalledWith("2026-04-25");
    });

    it("leaves a time of day alone", () => {
      const onChange = vi.fn();
      const slot: FieldDef = { name: "slot", type: "time", label: "Slot" };
      render(<TimeWidget def={slot} value="09:00" onChange={onChange} />);
      expect(screen.getByLabelText("Slot")).toHaveValue("09:00");
      fireEvent.change(screen.getByLabelText("Slot"), { target: { value: "10:30" } });
      expect(onChange).toHaveBeenLastCalledWith("10:30");
    });
  },
);

describe("DateWidget in another zone", () => {
  afterEach(() => {
    vi.useRealTimers();
    setTimeZone(null);
  });

  it("marks the day it is for the person, and never moves the value", async () => {
    vi.useFakeTimers({ now: new Date("2026-12-31T23:30:00Z"), toFake: ["Date"] });
    setTimeZone("Europe/Budapest");
    const day: FieldDef = { name: "day", type: "date", label: "Day" };
    render(<DateWidget def={day} value="2027-01-05" onChange={vi.fn()} />);
    expect(formatFieldValue(day, "2027-01-05", { locale: "hu", yes: "", no: "" })).toMatch(/05/);
    await userEvent.click(screen.getByLabelText("Day"));
    expect(document.querySelector("[data-today]")).toHaveAttribute("data-day", "2027-01-01");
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
