import { I18nProvider, useSessionStore } from "@justerp/engine";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
  Sheet,
  SheetContent,
  SheetTitle,
} from "@justerp/ui";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState, type JSX } from "react";
import { createMemoryRouter, Link, Outlet, RouterProvider } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { testI18nMessages } from "../test/render.js";
import { usePhoneViewport } from "../test/viewport.js";
import { NavigationGuard } from "./NavigationGuard.js";
import { forgetUnsavedChanges, leaveSafely, useUnsavedChanges } from "./unsavedChanges.js";

function EditPage(): JSX.Element {
  const [text, setText] = useState("");
  const [open, setOpen] = useState(false);
  useUnsavedChanges(text !== "");
  return (
    <>
      <h1>Edit</h1>
      <input aria-label="Text" value={text} onChange={(event) => setText(event.target.value)} />
      <button type="button" onClick={() => setOpen(true)}>
        Open row
      </button>
      <Link to="/list">List</Link>
      <DropdownMenu>
        <DropdownMenuTrigger>More</DropdownMenuTrigger>
        <DropdownMenuContent>
          <DropdownMenuItem>Duplicate</DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
      <Sheet open={open} onOpenChange={setOpen}>
        <SheetContent aria-describedby={undefined}>
          <SheetTitle>Row</SheetTitle>
        </SheetContent>
      </Sheet>
    </>
  );
}

function renderApp(): ReturnType<typeof createMemoryRouter> {
  const router = createMemoryRouter(
    [
      {
        element: (
          <>
            <Outlet />
            <NavigationGuard />
          </>
        ),
        children: [
          { path: "/list", element: <h1>List page</h1> },
          { path: "/edit", element: <EditPage /> },
        ],
      },
    ],
    { initialEntries: ["/list", "/edit"], initialIndex: 1 },
  );
  render(
    <I18nProvider initialLanguage="en" initialMessages={testI18nMessages()}>
      <RouterProvider router={router} />
    </I18nProvider>,
  );
  return router;
}

function goBack(router: ReturnType<typeof createMemoryRouter>): Promise<void> {
  return act(async () => {
    await router.navigate(-1);
  });
}

beforeEach(() => {
  useSessionStore.getState().setSession({ tenantId: "t", userId: "u", accessToken: "token" });
});

afterEach(() => {
  forgetUnsavedChanges();
  vi.unstubAllGlobals();
});

describe("NavigationGuard", () => {
  it("lets go of a page without unsaved input", async () => {
    const router = renderApp();
    await goBack(router);
    expect(screen.getByRole("heading", { name: "List page" })).toBeInTheDocument();
  });

  it.each(["a link", "Back"])("asks before %s drops unsaved input", async (way) => {
    const user = userEvent.setup();
    const router = renderApp();
    await user.type(screen.getByLabelText("Text"), "draft");
    const leave = (): Promise<void> =>
      way === "Back" ? goBack(router) : user.click(screen.getByRole("link", { name: "List" }));

    await leave();
    expect(await screen.findByRole("alertdialog")).toHaveTextContent("Leave without saving?");
    await user.click(screen.getByRole("button", { name: "Keep editing" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
    expect(screen.getByLabelText("Text")).toHaveValue("draft");

    await leave();
    await user.click(await screen.findByRole("button", { name: "Leave" }));
    expect(await screen.findByRole("heading", { name: "List page" })).toBeInTheDocument();
  });

  it("closes an open sheet on a phone's Back, and stays on the page", async () => {
    usePhoneViewport();
    const user = userEvent.setup();
    const router = renderApp();
    await user.type(screen.getByLabelText("Text"), "draft");
    await user.click(screen.getByRole("button", { name: "Open row" }));
    expect(await screen.findByRole("dialog", { name: "Row" })).toBeInTheDocument();

    await goBack(router);

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Text")).toHaveValue("draft");
    // With the sheet gone, Back means leaving again.
    await goBack(router);
    expect(await screen.findByRole("alertdialog")).toBeInTheDocument();
  });

  it("closes an open menu on a phone's Back", async () => {
    usePhoneViewport();
    const user = userEvent.setup();
    const router = renderApp();
    await user.click(screen.getByRole("button", { name: "More" }));
    expect(await screen.findByRole("menu")).toBeInTheDocument();

    await goBack(router);

    await waitFor(() => expect(screen.queryByRole("menu")).not.toBeInTheDocument());
    expect(screen.getByRole("heading", { name: "Edit" })).toBeInTheDocument();
  });

  it("goes on by itself when a save finishes while it asks", async () => {
    const user = userEvent.setup();
    const router = renderApp();
    await user.type(screen.getByLabelText("Text"), "draft");
    await goBack(router);
    expect(await screen.findByRole("alertdialog")).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Text"), { target: { value: "" } });

    expect(await screen.findByRole("heading", { name: "List page" })).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
  });

  it("takes another step once, also when a save finishes while it asks", async () => {
    const user = userEvent.setup();
    renderApp();
    const signOut = vi.fn();
    await user.type(screen.getByLabelText("Text"), "draft");
    act(() => leaveSafely(signOut));
    await screen.findByRole("alertdialog");

    fireEvent.change(screen.getByLabelText("Text"), { target: { value: "" } });

    await waitFor(() => expect(signOut).toHaveBeenCalledOnce());
    await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
  });

  it("asks before another step that leaves, such as signing out", async () => {
    const user = userEvent.setup();
    renderApp();
    const signOut = vi.fn();
    act(() => leaveSafely(signOut));
    expect(signOut).toHaveBeenCalledOnce();

    signOut.mockReset();
    await user.type(screen.getByLabelText("Text"), "draft");
    act(() => leaveSafely(signOut));
    expect(signOut).not.toHaveBeenCalled();
    await user.click(await screen.findByRole("button", { name: "Leave" }));
    expect(signOut).toHaveBeenCalledOnce();
  });

  it("does not hold anybody back whose session has ended", async () => {
    const user = userEvent.setup();
    const router = renderApp();
    await user.type(screen.getByLabelText("Text"), "draft");
    act(() => useSessionStore.getState().clearSession());
    await goBack(router);
    expect(screen.getByRole("heading", { name: "List page" })).toBeInTheDocument();
  });

  it("has the browser ask before a reload, only with unsaved input", async () => {
    const user = userEvent.setup();
    renderApp();
    const reload = (): boolean => {
      const event = new Event("beforeunload", { cancelable: true });
      window.dispatchEvent(event);
      return event.defaultPrevented;
    };
    expect(reload()).toBe(false);
    await user.type(screen.getByLabelText("Text"), "draft");
    expect(reload()).toBe(true);
  });
});
