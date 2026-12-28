// @vitest-environment justerp-jsdom
import "@testing-library/jest-dom/vitest";
import { I18nProvider } from "@justerp/engine";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { WidgetGallery } from "./gallery.js";
import { testI18nMessages } from "./test/render.js";

function renderGallery(): void {
  render(
    <I18nProvider initialLanguage="en" initialMessages={testI18nMessages()}>
      <WidgetGallery />
    </I18nProvider>,
  );
}

describe("WidgetGallery", () => {
  it("renders one control per widget family", () => {
    renderGallery();
    expect(screen.getByRole("heading", { name: "Field widgets" })).toBeInTheDocument();
    expect(screen.getByLabelText("Name")).toBeInTheDocument();
    expect(screen.getByLabelText("Terms")).toBeInTheDocument();
    expect(screen.getByLabelText("Age")).toBeInTheDocument();
    expect(screen.getByLabelText("Total")).toBeInTheDocument();
    expect(screen.getByLabelText("Active")).toBeInTheDocument();
    expect(screen.getByLabelText("Day")).toBeInTheDocument();
    expect(screen.getByLabelText("Status")).toBeInTheDocument();
    expect(screen.getByLabelText("Customer")).toBeInTheDocument();
    expect(screen.getByLabelText("Party")).toBeInTheDocument();
    expect(screen.getByLabelText("Lines")).toBeInTheDocument();
    expect(screen.getByLabelText("Meta")).toBeInTheDocument();
    expect(screen.getByLabelText("Summary")).toHaveDisplayValue(/^Total:/);
  });

  it("reveals the billing reason only while status is To Bill", async () => {
    const user = userEvent.setup();
    renderGallery();
    expect(screen.queryByLabelText("Billing reason")).not.toBeInTheDocument();
    await user.click(screen.getByLabelText("Status"));
    await user.click(await screen.findByRole("option", { name: "To Bill" }));
    expect(screen.getByLabelText("Billing reason")).toBeInTheDocument();
    await user.click(screen.getByLabelText("Status"));
    await user.click(await screen.findByRole("option", { name: "Draft" }));
    expect(screen.queryByLabelText("Billing reason")).not.toBeInTheDocument();
  });
});
