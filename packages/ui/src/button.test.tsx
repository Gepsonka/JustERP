// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { Button } from "./button.js";

/**
 * The Button's contract: every variant styles only through design-token
 * utilities (`bg-destructive`, `rounded-md`, …). The browser-side specs prove
 * those utilities resolve to the theme; here we prove each variant uses them.
 */
describe("Button", () => {
  it("styles the default variant with surface tokens and the radius token", () => {
    render(<Button>Save</Button>);
    const button = screen.getByRole("button", { name: "Save" });
    expect(button.className).toContain("bg-background");
    expect(button.className).toContain("text-foreground");
    expect(button.className).toContain("border-border");
    expect(button.className).toContain("rounded-md");
  });

  it("styles the destructive variant with the destructive tokens, not literals", () => {
    render(<Button variant="destructive">Delete</Button>);
    const button = screen.getByRole("button", { name: "Delete" });
    expect(button.className).toContain("bg-destructive");
    expect(button.className).toContain("text-destructive-foreground");
    expect(button.className).not.toContain("bg-red-600");
    expect(button.className).not.toContain("text-white");
    // No conflicting color set: the stylesheet order must never decide.
    expect(button.className).not.toContain("bg-background");
    expect(button.className).not.toContain("text-foreground");
    expect(button.className).not.toContain("border-border");
  });

  it("keeps the radius token on every variant", () => {
    const { rerender } = render(<Button variant="outline">Edit</Button>);
    expect(screen.getByRole("button", { name: "Edit" }).className).toContain("rounded-md");
    rerender(<Button variant="ghost">Cancel</Button>);
    expect(screen.getByRole("button", { name: "Cancel" }).className).toContain("rounded-md");
  });
});
