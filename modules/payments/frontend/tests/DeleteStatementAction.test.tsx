import { I18nProvider } from "@justerp/engine";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { DeleteStatementAction } from "../src/DeleteStatementButton.js";
import "../src/index.js";

const DOC = { id: "stmt-1", name: "BST-2026-00001", version: 2 };

function Address() {
  return <p>at {useLocation().pathname}</p>;
}

function open(mayDelete: boolean, doc: unknown = DOC, documentId?: string) {
  const sent: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn().mockImplementation((url: string, init?: RequestInit) => {
      sent.push(`${init?.method ?? "GET"} ${url}`);
      return Promise.resolve(
        init?.method === "DELETE"
          ? new Response(null, { status: 204 })
          : Response.json({ caller_rights: { delete: mayDelete } }),
      );
    }),
  );
  render(
    <MemoryRouter initialEntries={["/app/payments.BankStatement/stmt-1"]}>
      <I18nProvider initialLanguage="hu">
        <DeleteStatementAction documentId={documentId} doc={doc} />
        <Address />
      </I18nProvider>
    </MemoryRouter>,
  );
  return sent;
}

beforeEach(() => {
  vi.unstubAllGlobals();
});

describe("DeleteStatementAction", () => {
  it("deletes the statement and goes back to the list", async () => {
    const user = userEvent.setup();
    const sent = open(true, DOC, "stmt-1");
    await user.click(await screen.findByRole("button", { name: "Kivonat törlése" }));
    const question = screen.getByRole("alertdialog", {
      name: "Törli ezt a kivonatot: BST-2026-00001?",
    });
    await user.click(within(question).getByRole("button", { name: "Kivonat törlése" }));
    expect(await screen.findByText("at /app/payments.BankStatement")).toBeVisible();
    expect(sent.at(-1)).toBe("DELETE /api/v1/resource/payments.BankStatement/stmt-1");
  });

  it("offers nothing without the right, and nothing for a new statement", async () => {
    const sent = open(false, DOC, "stmt-1");
    await vi.waitFor(() => expect(sent).toHaveLength(1));
    await Promise.resolve();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    expect(open(true, {})).toEqual([]);
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });
});
