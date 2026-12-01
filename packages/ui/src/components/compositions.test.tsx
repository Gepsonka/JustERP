// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import * as React from "react";
import { describe, expect, it } from "vitest";
import { ConfirmDialog } from "./confirm-dialog.js";
import { StatusBadge } from "./status-badge.js";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogTitle,
  AlertDialogTrigger,
} from "./ui/alert-dialog.js";
import {
  Command,
  CommandEmpty,
  CommandGroup,
  CommandInput,
  CommandItem,
  CommandList,
} from "./ui/command.js";
import { Dialog, DialogContent, DialogTitle, DialogTrigger } from "./ui/dialog.js";
import { Toaster, toast } from "./ui/sonner.js";

// cmdk observes listbox resizes; jsdom does not ship ResizeObserver.
if (typeof globalThis.ResizeObserver === "undefined") {
  globalThis.ResizeObserver = class {
    observe(): void {}
    unobserve(): void {}
    disconnect(): void {}
  };
}
// eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- jsdom and older browsers can lack this API although lib.dom types it as always present
if (typeof Element !== "undefined" && !Element.prototype.scrollIntoView) {
  Element.prototype.scrollIntoView = function scrollIntoView(): void {};
}

describe("StatusBadge", () => {
  it("renders the success tone with soft tokens and keeps the text", () => {
    render(<StatusBadge tone="success">Paid</StatusBadge>);
    const badge = screen.getByText("Paid");
    expect(badge.className).toContain("bg-success-soft");
    expect(badge.className).toContain("text-success-soft-foreground");
  });

  it("renders the neutral tone as secondary", () => {
    render(<StatusBadge>Draft</StatusBadge>);
    expect(screen.getByText("Draft").className).toContain("bg-secondary");
  });
});

describe("Dialog focus", () => {
  it("moves focus into the dialog on open and restores it to the trigger on close", async () => {
    const user = userEvent.setup();
    render(
      <Dialog>
        <DialogTrigger asChild>
          <button type="button">Open settings</button>
        </DialogTrigger>
        <DialogContent>
          <DialogTitle>Settings</DialogTitle>
          <button type="button">Inside</button>
        </DialogContent>
      </Dialog>,
    );
    const trigger = screen.getByRole("button", { name: "Open settings" });
    await user.click(trigger);
    const dialog = await screen.findByRole("dialog", { name: "Settings" });
    await waitFor(() => {
      expect(dialog.contains(document.activeElement)).toBe(true);
    });
    await user.keyboard("{Escape}");
    await waitFor(() => {
      expect(screen.queryByRole("dialog", { name: "Settings" })).not.toBeInTheDocument();
    });
    expect(trigger).toHaveFocus();
  });
});

describe("AlertDialog focus", () => {
  it("traps focus while open and restores it to the trigger on cancel", async () => {
    const user = userEvent.setup();
    render(
      <AlertDialog>
        <AlertDialogTrigger asChild>
          <button type="button">Delete record</button>
        </AlertDialogTrigger>
        <AlertDialogContent>
          <AlertDialogTitle>Are you sure?</AlertDialogTitle>
          <AlertDialogCancel>Cancel</AlertDialogCancel>
          <AlertDialogAction>Confirm</AlertDialogAction>
        </AlertDialogContent>
      </AlertDialog>,
    );
    const trigger = screen.getByRole("button", { name: "Delete record" });
    await user.click(trigger);
    const dialog = await screen.findByRole("alertdialog", { name: "Are you sure?" });
    await waitFor(() => {
      expect(dialog.contains(document.activeElement)).toBe(true);
    });
    // Tab cycles inside the dialog: focus stays trapped.
    await user.tab();
    expect(dialog.contains(document.activeElement)).toBe(true);
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() => {
      expect(screen.queryByRole("alertdialog", { name: "Are you sure?" })).not.toBeInTheDocument();
    });
    expect(trigger).toHaveFocus();
  });
});

describe("Dialog overlays", () => {
  it("renders the token-based dimming backdrop", async () => {
    const user = userEvent.setup();
    render(
      <AlertDialog>
        <AlertDialogTrigger asChild>
          <button type="button">Delete record</button>
        </AlertDialogTrigger>
        <AlertDialogContent>
          <AlertDialogTitle>Are you sure?</AlertDialogTitle>
          <AlertDialogCancel>Cancel</AlertDialogCancel>
          <AlertDialogAction>Confirm</AlertDialogAction>
        </AlertDialogContent>
      </AlertDialog>,
    );
    await user.click(screen.getByRole("button", { name: "Delete record" }));
    await screen.findByRole("alertdialog", { name: "Are you sure?" });
    // The backdrop uses the `overlay` token (no literal color); the
    // `opacity-80` utility carries the translucency because Tailwind 3
    // drops opacity modifiers on var-based token colors.
    const overlay = document.querySelector(".bg-overlay");
    expect(overlay).not.toBeNull();
    expect(overlay).toHaveClass("opacity-80");
    // AlertDialog keeps its explicit-action contract: an overlay click
    // does not dismiss it (Radix blocks pointer-down-outside); only an
    // explicit Cancel/Confirm closes, with focus restored to the trigger.
    if (overlay instanceof HTMLElement) await user.click(overlay);
    expect(await screen.findByRole("alertdialog", { name: "Are you sure?" })).toBeVisible();
  });
});

describe("ConfirmDialog", () => {
  it("confirms and closes on the confirm action", async () => {
    const user = userEvent.setup();
    let confirmed = 0;
    let open = true;
    function Harness(): React.JSX.Element {
      const [isOpen, setIsOpen] = React.useState(true);
      open = isOpen;
      return (
        <ConfirmDialog
          open={isOpen}
          onOpenChange={setIsOpen}
          title="Discard changes?"
          description="Unsaved changes will be lost."
          confirmLabel="Discard"
          onConfirm={() => {
            confirmed += 1;
          }}
        />
      );
    }
    render(<Harness />);
    await user.click(await screen.findByRole("button", { name: "Discard" }));
    expect(confirmed).toBe(1);
    expect(open).toBe(false);
  });
});

describe("Sonner toasts", () => {
  it("auto-dismisses after the duration", async () => {
    render(<Toaster />);
    act(() => {
      toast("Saved", { duration: 100 });
    });
    expect(await screen.findByText("Saved")).toBeInTheDocument();
    await waitFor(
      () => {
        expect(screen.queryByText("Saved")).not.toBeInTheDocument();
      },
      { timeout: 3000 },
    );
  });
});

describe("Command", () => {
  it("filters items and selects on click", async () => {
    const user = userEvent.setup();
    const selected: string[] = [];
    render(
      <Command label="Jump to">
        <CommandInput placeholder="Search…" />
        <CommandList>
          <CommandEmpty>No results.</CommandEmpty>
          <CommandGroup heading="Pages">
            <CommandItem value="invoices" onSelect={(value) => selected.push(value)}>
              Invoices
            </CommandItem>
            <CommandItem value="customers" onSelect={(value) => selected.push(value)}>
              Customers
            </CommandItem>
          </CommandGroup>
        </CommandList>
      </Command>,
    );
    await user.click(screen.getByPlaceholderText("Search…"));
    await user.keyboard("cust");
    await waitFor(() => {
      expect(screen.queryByText("Invoices")).not.toBeInTheDocument();
    });
    expect(screen.getByText("Customers")).toBeInTheDocument();
    await user.click(screen.getByText("Customers"));
    expect(selected).toEqual(["customers"]);
  });
});
