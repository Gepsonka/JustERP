// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { expect, it, vi } from "vitest";
import { type LinkOption, LinkWidget } from "./LinkWidget.js";
import { PendingLinksScope } from "./PendingLinksScope.js";
import { useAfterLinks } from "./useAfterLinks.js";

it("runs the action with the record that was found, not with the one before", async () => {
  const send = vi.fn();
  let answer: (options: LinkOption[]) => void = () => undefined;
  const search = (): Promise<LinkOption[]> =>
    new Promise((resolve) => {
      answer = resolve;
    });
  function Dialog() {
    const [account, setAccount] = useState<unknown>("cash");
    const { links, run, waiting } = useAfterLinks(() => void send(account));
    return (
      <PendingLinksScope links={links}>
        <LinkWidget
          def={{ name: "account", type: "link", label: "Account" }}
          value={account}
          onChange={setAccount}
          onSearch={search}
        />
        <button type="button" disabled={waiting} onClick={run}>
          Send
        </button>
      </PendingLinksScope>
    );
  }
  render(<Dialog />);
  const user = userEvent.setup();
  act(() => screen.getByRole("combobox", { name: "Account" }).focus());
  await user.keyboard("bank{Tab}");
  const button = screen.getByRole("button", { name: "Send" });
  await user.click(button);
  expect(button).toBeDisabled();
  // Nothing is rendered before the end of this, as when React is busy.
  await act(async () => {
    answer([{ id: "bank", label: "Bank" }]);
    await new Promise((resolve) => setTimeout(resolve));
  });
  expect(send).toHaveBeenCalledExactlyOnceWith("bank");
  expect(button).toBeEnabled();
});
