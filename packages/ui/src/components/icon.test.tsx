// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { render, screen } from "@testing-library/react";
import { FileText } from "lucide-react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Icon, defaultIcons, registerIcons, resolveIcon } from "./icon.js";

function renderSvg(name: unknown): SVGSVGElement {
  const { container } = render(<Icon name={name as string} />);
  const svg = container.querySelector("svg");
  expect(svg).not.toBeNull();
  return svg as SVGSVGElement;
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("resolveIcon", () => {
  it("resolves a known PascalCase name", () => {
    expect(resolveIcon("Gift")).not.toBeNull();
  });

  it.each([
    ["gift", "Gift"],
    ["shopping-cart", "ShoppingCart"],
    ["shopping_cart", "ShoppingCart"],
    ["shopping cart", "ShoppingCart"],
    ["ShoppingCart", "ShoppingCart"],
  ])("normalises %s to %s", (name, canonical) => {
    expect(resolveIcon(name)).toBe(resolveIcon(canonical));
  });

  it.each([[""], ["   "], [null], [undefined], [42], ["NoSuchIconAnywhere"]])(
    "returns null for %s",
    (name) => {
      expect(resolveIcon(name)).toBeNull();
    },
  );
});

describe("Icon", () => {
  it("renders the resolved icon for a PascalCase name", () => {
    const gift = renderSvg("Gift");
    const users = renderSvg("Users");
    expect(gift.innerHTML).not.toBe("");
    expect(gift.innerHTML).not.toBe(users.innerHTML);
  });

  it("renders the same icon for kebab-case as for PascalCase", () => {
    expect(renderSvg("shopping-cart").innerHTML).toBe(renderSvg("ShoppingCart").innerHTML);
  });

  it("renders the neutral fallback for an unknown name and warns once", () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const first = renderSvg("NoSuchIconXyz");
    const second = renderSvg("NoSuchIconXyz");
    expect(first.innerHTML).toBe(renderSvg("CircleQuestionMark").innerHTML);
    expect(first.innerHTML).not.toBe("");
    expect(second.innerHTML).toBe(first.innerHTML);
    const calls = warn.mock.calls.filter((args) => String(args[0]).includes("NoSuchIconXyz"));
    expect(calls).toHaveLength(1);
  });

  it("renders the neutral fallback for an empty name without throwing", () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    expect(renderSvg("").innerHTML).toBe(renderSvg("CircleQuestionMark").innerHTML);
  });

  it("is decorative by default", () => {
    const svg = renderSvg("Gift");
    expect(svg).toHaveAttribute("aria-hidden", "true");
    expect(svg).not.toHaveAttribute("role");
  });

  it("is meaningful with an accessible name when aria-label is given", () => {
    render(<Icon name="Gift" aria-label="Gifts" />);
    const svg = screen.getByRole("img", { name: "Gifts" });
    expect(svg.tagName.toLowerCase()).toBe("svg");
    expect(svg).not.toHaveAttribute("aria-hidden");
  });

  it("is meaningful with an accessible name when title is given", () => {
    const { container } = render(<Icon name="Gift" title="Gifts" />);
    const svg = container.querySelector("svg");
    expect(svg).toHaveAttribute("role", "img");
    expect(svg).not.toHaveAttribute("aria-hidden");
    expect(svg?.querySelector("title")?.textContent).toBe("Gifts");
  });

  it("prefers aria-label over title for the accessible name", () => {
    render(<Icon name="Gift" aria-label="Presents" title="Gifts" />);
    expect(screen.getByRole("img", { name: "Presents" })).toBeInTheDocument();
  });

  it("supports icons added with registerIcons", () => {
    registerIcons({ TestModuleWidget: FileText });
    expect(resolveIcon("TestModuleWidget")).toBe(FileText);
    expect(resolveIcon("test-module-widget")).toBe(FileText);
    expect(renderSvg("TestModuleWidget").innerHTML).toBe(renderSvg("FileText").innerHTML);
  });

  it("only contains valid lucide-react exports", () => {
    for (const [name, Component] of Object.entries(defaultIcons)) {
      const { container, unmount } = render(<Component aria-hidden="true" />);
      const svg = container.querySelector("svg");
      expect(svg, name).not.toBeNull();
      expect(svg?.innerHTML, name).not.toBe("");
      unmount();
    }
  });
});
