import { I18nProvider } from "@justerp/engine";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it } from "vitest";
import { FakeAuthSidecar } from "../test/msw/auth.js";
import { server } from "../test/msw/server.js";
import { testI18nMessages } from "../test/render.js";
import { ResetPasswordPage } from "./ResetPasswordPage.js";

let sidecar = new FakeAuthSidecar();

function renderPage(route: string): void {
  render(
    <I18nProvider initialLanguage="en" initialMessages={testI18nMessages()}>
      <MemoryRouter initialEntries={[route]}>
        <Routes>
          <Route path="/reset-password" element={<ResetPasswordPage />} />
          <Route path="/login" element={<p>Sign-in page</p>} />
        </Routes>
      </MemoryRouter>
    </I18nProvider>,
  );
}

beforeEach(() => {
  sidecar = new FakeAuthSidecar();
  server.use(...sidecar.handlers());
});

describe("ResetPasswordPage", () => {
  it("saves the new password with the link's token, then returns to sign-in", async () => {
    sidecar.resetTokens.add("recovery-token");
    const user = userEvent.setup();
    renderPage("/reset-password?token=recovery-token");

    await user.type(screen.getByLabelText("New password"), "fresh-secret-1");
    await user.click(screen.getByRole("button", { name: "Save password" }));

    expect(await screen.findByText("Sign-in page")).toBeInTheDocument();
    expect(sidecar.callsTo("reset-password")[0]?.body).toEqual({
      token: "recovery-token",
      newPassword: "fresh-secret-1",
    });
  });

  it("shows the sidecar's error for an expired link", async () => {
    const user = userEvent.setup();
    renderPage("/reset-password?token=expired");

    await user.type(screen.getByLabelText("New password"), "fresh-secret-1");
    await user.click(screen.getByRole("button", { name: "Save password" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Invalid token");
  });

  it("refuses short passwords locally", async () => {
    const user = userEvent.setup();
    renderPage("/reset-password?token=recovery-token");

    await user.type(screen.getByLabelText("New password"), "short");
    await user.click(screen.getByRole("button", { name: "Save password" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Use at least 8 characters.");
    expect(sidecar.callsTo("reset-password")).toHaveLength(0);
  });

  it("explains a link without a token", async () => {
    renderPage("/reset-password");

    expect(await screen.findByRole("alert")).toHaveTextContent("This link is incomplete.");
    expect(screen.getByRole("link", { name: "Back to sign-in" })).toHaveAttribute("href", "/login");
  });
});
