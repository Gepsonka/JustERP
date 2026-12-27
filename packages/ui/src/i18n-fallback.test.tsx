// @vitest-environment jsdom
import { I18nProvider, registerKernelCatalogs, useI18n } from "@justerp/engine";
import { cleanup, render, screen } from "@testing-library/react";
import type { JSX } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

function Text({ name }: { name: string }): JSX.Element {
  return <p>{useI18n().t(name)}</p>;
}

function show(name: string): void {
  render(
    <I18nProvider initialLanguage="hu">
      <Text name={name} />
    </I18nProvider>,
  );
}

beforeEach(() => {
  vi.spyOn(console, "warn").mockImplementation(() => {});
});

afterEach(() => {
  cleanup();
  registerKernelCatalogs({});
  vi.restoreAllMocks();
});

it("shows kernel texts in English until the catalog has loaded, never their keys", async () => {
  let load = (_: { default: Record<string, string> }): void => {};
  const loading = new Promise<{ default: Record<string, string> }>((resolve) => {
    load = resolve;
  });
  registerKernelCatalogs({ "hu.json": () => loading });
  show("access.common.close");
  expect(screen.getByText("Close")).toBeTruthy();
  load({ default: { "access.common.close": "Bezárás" } });
  expect(await screen.findByText("Bezárás")).toBeTruthy();
  expect(console.warn).not.toHaveBeenCalled();
});

it("shows the key of a text nobody has written, and warns", () => {
  show("nothing.like_this");
  expect(screen.getByText("nothing.like_this")).toBeTruthy();
  expect(console.warn).toHaveBeenCalledWith("[i18n] missing key nothing.like_this");
});
