import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterEach } from "vitest";

afterEach(() => {
  cleanup();
});

// jsdom has no layout, so it does not scroll.
Element.prototype.scrollIntoView = function scrollIntoView(): void {};
