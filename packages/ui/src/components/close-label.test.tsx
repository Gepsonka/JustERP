// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { I18nProvider, registerKernelCatalogs } from "@justerp/engine";
import { render, screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import hungarian from "../../../erp-core/src/erp_core/i18n/catalogs/hu.json";
import { Dialog, DialogContent, DialogTitle } from "./ui/dialog.js";
import { Sheet, SheetContent, SheetTitle } from "./ui/sheet.js";

const messages = Object.fromEntries(
  Object.entries(hungarian).filter(
    (entry): entry is [string, string] => typeof entry[1] === "string",
  ),
);

afterEach(() => {
  registerKernelCatalogs({});
});

it.each([
  [
    "dialog",
    <Dialog key="dialog" open>
      <DialogContent aria-describedby={undefined}>
        <DialogTitle>Partner</DialogTitle>
      </DialogContent>
    </Dialog>,
  ],
  [
    "sheet",
    <Sheet key="sheet" open>
      <SheetContent aria-describedby={undefined}>
        <SheetTitle>Partner</SheetTitle>
      </SheetContent>
    </Sheet>,
  ],
])("names the close button of a %s in the reader's language", async (_name, element) => {
  registerKernelCatalogs({ "hu.json": () => Promise.resolve({ default: messages }) });
  const { unmount } = render(<I18nProvider initialLanguage="hu">{element}</I18nProvider>);
  expect(await screen.findByRole("button", { name: "Bezárás" })).toBeInTheDocument();
  unmount();
  render(element);
  expect(screen.getByRole("button", { name: "Close" })).toBeInTheDocument();
});
