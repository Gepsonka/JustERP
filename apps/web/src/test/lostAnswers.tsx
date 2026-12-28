/** A form over a {@link WriteBackend}, and what a person does with it. */
import { resourceKeys, useUiStore } from "@justerp/engine";
import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useLocation } from "react-router-dom";
import { expect } from "vitest";
import { FormView } from "../views/FormView.js";
import { server } from "./msw/server.js";
import { renderWithProviders, testQueryClient } from "./render.js";
import { ENTITY, type Row, WriteBackend } from "./writeBackend.js";

function Place() {
  return <p data-testid="place">{useLocation().pathname}</p>;
}

export let backend: WriteBackend;
export let user: ReturnType<typeof userEvent.setup>;
export let queryClient: ReturnType<typeof testQueryClient>;

/** Before each test. */
export function start(): void {
  backend = new WriteBackend();
  server.use(...backend.handlers());
  user = userEvent.setup();
  queryClient = testQueryClient();
  useUiStore.getState().clearToasts();
}

export function open(documentId: string | null): void {
  renderWithProviders(
    <>
      <FormView entity={ENTITY} documentId={documentId} />
      <Place />
    </>,
    { queryClient },
  );
}

export function openStored(docstatus = 0): Row {
  const row = backend.add({ id: "rec-1", customer_name: "Acme", phone: "1", docstatus });
  open("rec-1");
  return row;
}

/** The stored record is loaded again, and the form has seen it. */
export async function loadAgain(): Promise<void> {
  await act(async () => {
    await queryClient.invalidateQueries({ queryKey: resourceKeys.all });
    // The query tells its readers a moment later.
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

export const field = (label: RegExp) => screen.findByLabelText<HTMLInputElement>(label);
export const press = async (name: string) =>
  user.click(await screen.findByRole("button", { name }));
export const UNANSWERED = /not known whether this went through/;
export const CONFLICT = /changed by someone else/;

export async function type(label: RegExp, text: string): Promise<void> {
  // A stored record opens as soon as its rights are known.
  await waitFor(async () => expect(await field(label)).not.toHaveAttribute("readonly"));
  const input = await field(label);
  await user.clear(input);
  await user.type(input, text);
}
