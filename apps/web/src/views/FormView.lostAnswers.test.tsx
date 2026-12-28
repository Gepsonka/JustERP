/** What a form does when an answer gets lost or two writes collide (#421). */
import { metaKeys, useUiStore } from "@justerp/engine";
import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { endSession, refreshAccessToken } from "../app/session.js";
import {
  backend,
  CONFLICT,
  field,
  loadAgain,
  open,
  openStored,
  press,
  queryClient,
  start,
  type,
  UNANSWERED,
  user,
} from "../test/lostAnswers.js";
import { FakeAuthSidecar } from "../test/msw/auth.js";
import { server } from "../test/msw/server.js";
import { BASE, type Fate, type Row } from "../test/writeBackend.js";

beforeEach(start);

describe("a new record whose answer gets lost", () => {
  it.each(["lost", "cut", "emptied"] as const)(
    "is created once, however often it is saved (%s)",
    async (how) => {
      open(null);
      await type(/Customer name/, "Acme");
      backend.fates = [how, how];
      await press("Save");
      expect(await screen.findByText(UNANSWERED)).toBeInTheDocument();
      await press("Save");
      expect(await screen.findByText(UNANSWERED)).toBeInTheDocument();
      await press("Try again");
      await waitFor(() => expect(screen.getByTestId("place")).toHaveTextContent("/rec-1"));
      expect(backend.rows).toHaveLength(1);
      expect(backend.rows[0]?.version).toBe(1);
    },
  );

  it("takes what was changed afterwards, also a field that was emptied", async () => {
    open(null);
    await type(/Customer name/, "Acme");
    await type(/Phone/, "1");
    backend.fates = ["lost"];
    await press("Save");
    await screen.findByText(UNANSWERED);
    await type(/Customer name/, "Acme Ltd");
    await user.clear(await field(/Phone/));
    await press("Save");
    await waitFor(() => expect(screen.getByTestId("place")).toHaveTextContent("/rec-1"));
    expect(backend.rows).toHaveLength(1);
    expect(backend.rows[0]).toMatchObject({ customer_name: "Acme Ltd", phone: null, version: 3 });
  });

  it("goes on with the same record when bringing it up to date fails too", async () => {
    open(null);
    await type(/Customer name/, "Acme");
    backend.fates = ["lost"];
    await press("Save");
    await screen.findByText(UNANSWERED);
    await type(/Customer name/, "Acme Ltd");
    // The key is refused, the earlier answer comes, and the change to it gets lost.
    backend.fates = [undefined, undefined, "lost"];
    await press("Save");
    await waitFor(() => expect(backend.writes).toBe(4));
    await screen.findByText(UNANSWERED);
    await type(/Customer name/, "Acme Inc");
    await press("Save");
    await waitFor(() => expect(screen.getByTestId("place")).toHaveTextContent("/rec-1"));
    expect(backend.rows).toHaveLength(1);
    expect(backend.rows[0]?.customer_name).toBe("Acme Inc");
  });

  it("leads to the record when a colleague has changed it meanwhile", async () => {
    open(null);
    await type(/Customer name/, "Acme");
    backend.fates = ["lost"];
    await press("Save");
    await screen.findByText(UNANSWERED);
    Object.assign(backend.rows[0] as Row, { phone: "theirs", version: 2, modified_by: "user-2" });
    await type(/Customer name/, "Acme Ltd");
    await press("Try again");
    expect(await screen.findByText(/had already created the record/)).toBeInTheDocument();
    expect(useUiStore.getState().toasts).toEqual([]);
    expect(await field(/Customer name/)).toHaveValue("Acme Ltd");
    expect(backend.rows).toEqual([expect.objectContaining({ customer_name: "Acme" })]);
    // The way there asks about what is not saved, like every other way out.
    await press("Open the record");
    await waitFor(() => expect(screen.getByTestId("place")).toHaveTextContent("/rec-1"));
  });

  it("is created once after an error of the server, whose text is shown", async () => {
    open(null);
    await type(/Customer name/, "Acme");
    backend.fates = ["trouble"];
    await press("Save");
    expect(await screen.findByText("Something went wrong")).toBeInTheDocument();
    await press("Save");
    await waitFor(() => expect(screen.getByTestId("place")).toHaveTextContent("/rec-1"));
    expect(backend.rows).toHaveLength(1);
  });

  it("is created with the newest content when it never arrived", async () => {
    open(null);
    await type(/Customer name/, "Acme");
    backend.fates = ["unsent"];
    await press("Save");
    await screen.findByText(UNANSWERED);
    await type(/Customer name/, "Acme Ltd");
    await press("Save");
    await waitFor(() => expect(screen.getByTestId("place")).toHaveTextContent("/rec-1"));
    expect(backend.rows).toEqual([expect.objectContaining({ customer_name: "Acme Ltd" })]);
    expect(backend.rows[0]?.version).toBe(1);
  });

  it("is let go by Discard: what comes next is another record", async () => {
    open(null);
    await type(/Customer name/, "Acme");
    backend.fates = ["lost"];
    await press("Save");
    await screen.findByText(UNANSWERED);
    await press("Discard");
    await waitFor(() => expect(screen.queryByText(UNANSWERED)).not.toBeInTheDocument());
    await type(/Customer name/, "Globex");
    await press("Save");
    await waitFor(() => expect(screen.getByTestId("place")).toHaveTextContent("/rec-2"));
    expect(backend.rows.map((row) => row.customer_name)).toEqual(["Acme", "Globex"]);
  });
});

describe("a change whose answer gets lost", () => {
  it("is taken back by emptying the field again", async () => {
    const row = openStored();
    row.phone = null;
    await loadAgain();
    await waitFor(async () => expect(await field(/Phone/)).toHaveValue(""));
    await type(/Phone/, "2");
    await type(/Customer name/, "Acme Ltd");
    backend.fates = ["lost"];
    await press("Save");
    await screen.findByText(UNANSWERED);
    await user.clear(await field(/Phone/));
    await press("Save");
    await waitFor(() => expect(useUiStore.getState().toasts).toHaveLength(1));
    expect(row).toMatchObject({ customer_name: "Acme Ltd", phone: null });
    expect(await field(/Phone/)).toHaveValue("");
  });

  it.each(["lost", "cut"] as const)(
    "is nobody else's: the next one goes on top (%s)",
    async (how) => {
      const row = openStored();
      await type(/Phone/, "2");
      backend.fates = [how];
      await press("Save");
      await screen.findByText(UNANSWERED);
      await type(/Phone/, "3");
      await press("Save");
      await waitFor(() => expect(row.phone).toBe("3"));
      await waitFor(() => expect(screen.queryByText(UNANSWERED)).not.toBeInTheDocument());
      expect(screen.queryByText(CONFLICT)).not.toBeInTheDocument();
      expect(await field(/Phone/)).toHaveValue("3");
    },
  );

  it("keeps the edits made since when the record is loaded again", async () => {
    const row = openStored();
    await type(/Phone/, "2");
    backend.fates = ["lost"];
    await press("Save");
    await screen.findByText(UNANSWERED);
    await type(/Customer name/, "Acme Ltd");
    await loadAgain();
    // Whose change was loaded is not guessed: the next save finds out.
    expect(screen.getByText(UNANSWERED)).toBeInTheDocument();
    expect(screen.queryByText(CONFLICT)).not.toBeInTheDocument();
    expect(await field(/Customer name/)).toHaveValue("Acme Ltd");
    expect(await field(/Phone/)).toHaveValue("2");
    await press("Save");
    await waitFor(() => expect(row).toMatchObject({ customer_name: "Acme Ltd", phone: "2" }));
    await waitFor(() => expect(screen.queryByText(UNANSWERED)).not.toBeInTheDocument());
    expect(screen.queryByText(CONFLICT)).not.toBeInTheDocument();
  });

  it("is over once the stored record is in the form: a colleague's change shows at once", async () => {
    const row = openStored();
    await type(/Phone/, "2");
    backend.fates = ["lost"];
    await press("Save");
    await screen.findByText(UNANSWERED);
    // Taken back by hand, so nothing keeps the stored record out.
    await type(/Phone/, "1");
    await loadAgain();
    await waitFor(async () => expect(await field(/Phone/)).toHaveValue("2"));
    await type(/Phone/, "3");
    Object.assign(row, { phone: "theirs", version: row.version + 1 });
    await loadAgain();
    expect(await screen.findByText(CONFLICT)).toBeInTheDocument();
  });

  it("is not confused with one from the same person's other tab", async () => {
    const row = openStored();
    await type(/Phone/, "2");
    backend.fates = ["unsent"];
    await press("Save");
    await screen.findByText(UNANSWERED);
    Object.assign(row, { phone: "from the other tab", version: 2, modified_by: "user-1" });
    await loadAgain();
    await press("Try again");
    expect(await screen.findByText(CONFLICT)).toBeInTheDocument();
    expect(row.phone).toBe("from the other tab");
    await press("Reload");
    await waitFor(async () => expect(await field(/Phone/)).toHaveValue("from the other tab"));
  });

  it("gives way to what is stored when the edits are discarded", async () => {
    openStored();
    await type(/Phone/, "2");
    backend.fates = ["lost"];
    await press("Save");
    await screen.findByText(UNANSWERED);
    await type(/Phone/, "3");
    await loadAgain();
    await press("Discard");
    await waitFor(async () => expect(await field(/Phone/)).toHaveValue("2"));
    expect(screen.queryByText(CONFLICT)).not.toBeInTheDocument();
  });

  it("stays open through a 503, which says nothing about the first attempt", async () => {
    const row = openStored();
    await type(/Phone/, "2");
    backend.fates = ["lost", "busy"];
    await press("Save");
    await screen.findByText(UNANSWERED);
    await press("Try again");
    await waitFor(() => expect(backend.writes).toBe(2));
    expect(await screen.findByText(UNANSWERED)).toBeInTheDocument();
    await press("Try again");
    await waitFor(() => expect(screen.queryByText(UNANSWERED)).not.toBeInTheDocument());
    expect(row).toMatchObject({ phone: "2", version: 3 });
  });

  it("leaves alone what reaches the form while a save is on its way (an upload, say)", async () => {
    const row = openStored();
    await type(/Customer name/, "Acme Ltd");
    const phone = await field(/Phone/);
    server.events.on("request:start", ({ request }) => {
      if (request.method === "PATCH") fireEvent.change(phone, { target: { value: "2" } });
    });
    await press("Save");
    await waitFor(() => expect(row.customer_name).toBe("Acme Ltd"));
    server.events.removeAllListeners();
    await waitFor(() => expect(screen.getByRole("button", { name: "Save" })).toBeEnabled());
    expect(row.phone).toBe("1");
    expect(phone).toHaveValue("2");
    expect(await screen.findByLabelText("Unsaved changes")).toBeInTheDocument();
  });

  it("does not hide what somebody else changed", async () => {
    const row = openStored();
    await type(/Phone/, "2");
    backend.fates = ["unsent"];
    await press("Save");
    await screen.findByText(UNANSWERED);
    Object.assign(row, { phone: "theirs", version: 2, modified_by: "user-2" });
    await press("Try again");
    expect(await screen.findByText(CONFLICT)).toBeInTheDocument();
    expect(row.phone).toBe("theirs");
  });
});

describe("a change whose answer gets lost on a form that closes since", () => {
  /** The save is on its way when the right to it goes, and the form hears of that. */
  async function saveAndClose(fate: Fate): Promise<void> {
    await type(/Phone/, "2");
    backend.fates = [fate];
    await press("Save");
    await screen.findByText(UNANSWERED);
    backend.noWrite = "share";
    await loadAgain();
    await waitFor(async () => expect(await field(/Phone/)).toHaveAttribute("readonly"));
    expect(screen.getByTestId("form-lock-reason")).toHaveTextContent("You can read this");
  }

  it("is settled too when only its field was closed", async () => {
    const row = openStored();
    await type(/Phone/, "2");
    backend.fates = ["lost"];
    await press("Save");
    await screen.findByText(UNANSWERED);
    backend.readOnlyFields = ["phone"];
    await loadAgain();
    await waitFor(async () => expect(await field(/Phone/)).toHaveAttribute("readonly"));
    expect(await field(/Customer name/)).not.toHaveAttribute("readonly");
    await press("Try again");
    await waitFor(() => expect(useUiStore.getState().toasts).toHaveLength(1));
    expect(backend.writes).toBe(2);
    expect(row).toMatchObject({ phone: "2", version: 3 });
  });

  it("says it, too, when the answer to what was typed later got lost as well", async () => {
    const row = openStored();
    await type(/Phone/, "2");
    backend.fates = ["lost"];
    await press("Save");
    await screen.findByText(UNANSWERED);
    await type(/Phone/, "3");
    // The key is used, the first save is found, and the second never arrives.
    backend.fates = [undefined, undefined, "unsent"];
    await press("Save");
    await waitFor(() => expect(backend.writes).toBe(4));
    await screen.findByText(UNANSWERED);
    backend.noWrite = "share";
    await loadAgain();
    await waitFor(async () => expect(await field(/Phone/)).toHaveAttribute("readonly"));
    await press("Try again");
    expect(await screen.findByText(/^Not saved: /)).toBeInTheDocument();
    expect(await field(/Phone/)).toHaveValue("3");
    await press("Discard");
    expect(await field(/Phone/)).toHaveValue("2");
    expect(row.phone).toBe("2");
  });

  it("does not call text saved whose field closed before it was sent", async () => {
    const row = openStored();
    await type(/Phone/, "2");
    backend.readOnlyFields = ["phone"];
    await loadAgain();
    await waitFor(async () => expect(await field(/Phone/)).toHaveAttribute("readonly"));
    await type(/Customer name/, "Acme Ltd");
    await press("Save");
    expect(await screen.findByText(/^Saved, except for Phone: /)).toBeInTheDocument();
    expect(useUiStore.getState().toasts).toEqual([]);
    expect(row).toMatchObject({ customer_name: "Acme Ltd", phone: "1" });
    expect(await field(/Phone/)).toHaveValue("2");
    await press("Discard");
    expect(await field(/Phone/)).toHaveValue("1");
    expect(await field(/Customer name/)).toHaveValue("Acme Ltd");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("keeps later text whose field closed while the save before it had no answer", async () => {
    // The first save says nothing of the phone, which is empty then.
    const row = backend.add({ id: "rec-1", customer_name: "Acme" });
    open("rec-1");
    await type(/Customer name/, "Acme Ltd");
    backend.fates = ["lost"];
    await press("Save");
    await screen.findByText(UNANSWERED);
    await type(/Customer name/, "Acme Kft");
    await type(/Phone/, "2");
    backend.readOnlyFields = ["phone"];
    await loadAgain();
    await waitFor(async () => expect(await field(/Phone/)).toHaveAttribute("readonly"));
    await press("Save");
    expect(await screen.findByText(/^Saved, except for Phone: /)).toBeInTheDocument();
    expect(useUiStore.getState().toasts).toEqual([]);
    expect(row).toMatchObject({ customer_name: "Acme Kft", version: 5 });
    expect(row.phone ?? "").toBe("");
    expect(await field(/Phone/)).toHaveValue("2");
    expect(screen.getByText("Unsaved changes")).toBeInTheDocument();
    await press("Discard");
    expect(await field(/Phone/)).toHaveValue("");
    expect(await field(/Customer name/)).toHaveValue("Acme Kft");
  });

  it("does not do so in a new record either, and makes no second one", async () => {
    open(null);
    await type(/Customer name/, "Acme");
    await type(/Phone/, "2");
    backend.readOnlyFields = ["phone"];
    await act(() => queryClient.invalidateQueries({ queryKey: metaKeys.all }));
    await waitFor(async () => expect(await field(/Phone/)).toHaveAttribute("readonly"));
    await press("Save");
    expect(await screen.findByText(/^Saved, except for Phone: /)).toBeInTheDocument();
    await type(/Customer name/, "Acme Ltd");
    await press("Save");
    expect(await screen.findByRole("button", { name: "Open the record" })).toBeInTheDocument();
    expect(await field(/Phone/)).toHaveValue("2");
    expect(backend.rows).toHaveLength(1);
  });

  it("keeps the focus on the page when the answer comes to a locked form", async () => {
    openStored();
    await saveAndClose("lost");
    await press("Try again");
    await waitFor(() => expect(useUiStore.getState().toasts).toHaveLength(1));
    expect(document.getElementById("form-document-status")).toHaveFocus();
  });

  it("keeps asking while there is still no answer", async () => {
    openStored();
    await saveAndClose("lost");
    backend.fates = ["lost"];
    await press("Try again");
    await waitFor(() => expect(backend.writes).toBe(2));
    expect(await screen.findByText(UNANSWERED)).toBeInTheDocument();
    await press("Try again");
    await waitFor(() => expect(useUiStore.getState().toasts).toHaveLength(1));
  });
});

describe("an answer that is no longer kept after an anonymization", () => {
  async function loseAnswerToNew(): Promise<void> {
    open(null);
    await type(/Customer name/, "Acme");
    await type(/Phone/, "1");
    backend.fates = ["lost"];
    await press("Save");
    await screen.findByText(UNANSWERED);
    backend.anonymize();
  }

  it("counts as saved, and leads to the new record", async () => {
    await loseAnswerToNew();
    await press("Try again");
    await waitFor(() => expect(screen.getByTestId("place")).toHaveTextContent("/rec-1"));
    expect(useUiStore.getState().toasts.map((item) => item.variant)).toEqual(["success"]);
    expect(backend.rows).toEqual([expect.objectContaining({ phone: null, version: 2 })]);
  });

  it("offers the way to the record when more was typed, and makes no second one", async () => {
    await loseAnswerToNew();
    await type(/Customer name/, "Acme Ltd");
    for (const button of ["Save", "Save"]) {
      await press(button);
      expect(await screen.findByText(/had already created the record/)).toBeInTheDocument();
    }
    expect(backend.rows).toEqual([expect.objectContaining({ customer_name: "Acme", phone: null })]);
    await press("Open the record");
    await waitFor(() => expect(screen.getByTestId("place")).toHaveTextContent("/rec-1"));
  });

  async function loseAnswerToChange(): Promise<Row> {
    const row = openStored();
    await type(/Phone/, "2");
    backend.fates = ["lost"];
    await press("Save");
    await screen.findByText(UNANSWERED);
    backend.anonymize();
    return row;
  }

  it("counts as saved, and shows what the record holds now", async () => {
    const row = await loseAnswerToChange();
    await press("Try again");
    await waitFor(async () => expect(await field(/Phone/)).toHaveValue(""));
    expect(screen.queryByText(UNANSWERED)).not.toBeInTheDocument();
    expect(screen.queryByText(CONFLICT)).not.toBeInTheDocument();
    expect(row.phone).toBeNull();
  });

  it("never brings erased values back with what was typed since", async () => {
    const row = await loseAnswerToChange();
    await type(/Customer name/, "Acme Ltd");
    await press("Save");
    expect(await screen.findByText(CONFLICT)).toBeInTheDocument();
    await press("Save");
    expect(await screen.findByText(CONFLICT)).toBeInTheDocument();
    // The second one is not even sent.
    expect(backend.writes).toBe(2);
    expect(row).toMatchObject({ customer_name: "Acme", phone: null });
    await press("Reload");
    await waitFor(async () => expect(await field(/Phone/)).toHaveValue(""));
  });

  it("counts as submitted", async () => {
    openStored();
    backend.fates = ["lost"];
    await press("Submit");
    await press("Submit");
    await screen.findByText(UNANSWERED);
    backend.anonymize();
    await press("Try again");
    expect(await screen.findByTitle("Document state: Submitted")).toBeInTheDocument();
    expect(screen.queryByText(CONFLICT)).not.toBeInTheDocument();
  });
});

describe("two writes at the same moment", () => {
  it.each([
    ["a new record", null],
    ["a stored one", "rec-1"],
  ])("are repeated once, and then offered again (%s)", async (_name, id) => {
    if (id === null) open(null);
    else openStored();
    await type(/Customer name/, "Globex");
    backend.fates = ["collision", "collision"];
    await press("Save");
    expect(await screen.findByText(/Somebody else was saving at the same moment/)).toBeVisible();
    expect(backend.writes).toBe(2);
    expect(screen.queryByText(CONFLICT)).not.toBeInTheDocument();
    await press("Try again");
    await waitFor(() => expect(backend.rows[0]?.customer_name).toBe("Globex"));
    expect(backend.rows).toHaveLength(1);
  });

  it("mean nothing to who submits: it goes through at the second attempt", async () => {
    const row = openStored();
    backend.fates = [undefined, "collision"];
    await press("Submit");
    await press("Submit");
    await waitFor(() => expect(row.docstatus).toBe(1));
    expect(screen.queryByText(CONFLICT)).not.toBeInTheDocument();
  });
});

describe("an action whose answer gets lost", () => {
  async function submitAndLoseAnswer(): Promise<Row> {
    const row = openStored();
    backend.fates = ["lost"];
    await press("Submit");
    await press("Submit");
    await screen.findByText(UNANSWERED);
    return row;
  }

  it("locks the form until the answer is there, so that no edit gets lost", async () => {
    const row = await submitAndLoseAnswer();
    expect(await field(/Phone/)).toHaveAttribute("readonly");
    expect(screen.getByTestId("form-lock-reason")).toHaveTextContent(/last action went through/);
    expect(screen.getByRole("button", { name: "Submit" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();

    await press("Try again");
    expect(await screen.findByTitle("Document state: Submitted")).toBeInTheDocument();
    expect(row.version).toBe(3);
    expect(screen.queryByText(UNANSWERED)).not.toBeInTheDocument();
  });

  it("stays locked when the server is busy at the second attempt", async () => {
    const row = await submitAndLoseAnswer();
    backend.fates = ["busy", "collision", "collision"];
    for (const writes of [2, 4]) {
      await press("Try again");
      await waitFor(() => expect(backend.writes).toBe(writes));
      expect(await screen.findByText(UNANSWERED)).toBeInTheDocument();
      expect(await field(/Phone/)).toHaveAttribute("readonly");
    }
    await press("Try again");
    expect(await screen.findByTitle("Document state: Submitted")).toBeInTheDocument();
    expect(row.version).toBe(3);
  });

  it("still asks for the answer after the record was loaded again", async () => {
    await submitAndLoseAnswer();
    await loadAgain();
    await press("Try again");
    expect(await screen.findByTitle("Document state: Submitted")).toBeInTheDocument();
    expect(screen.queryByText(CONFLICT)).not.toBeInTheDocument();
  });

  it("takes no new total for something typed, when it saves the edits first", async () => {
    const row = backend.add({
      id: "rec-1",
      customer_name: "Acme",
      lines: [{ item: "Bolt", qty: 1 }],
    });
    open("rec-1");
    await type(/^Quantity row 1$/, "2");
    // Open until now, so it might hold text of the user.
    backend.readOnlyFields = ["total"];
    await loadAgain();
    await waitFor(async () => expect(await field(/^Total/)).toHaveAttribute("readonly"));
    // The save makes 85.00 of it, and submitting rounds it.
    server.use(
      http.post(`${BASE}/rec-1/actions/submit`, () => {
        expect(row.total).toBe("85.00");
        return HttpResponse.json(Object.assign(row, { docstatus: 1, total: "90.00", version: 4 }));
      }),
    );
    await press("Submit");
    await press("Submit");
    await waitFor(async () => expect(await field(/^Total/)).toHaveValue("90.00"));
    expect(screen.queryByText("Unsaved changes")).not.toBeInTheDocument();
  });

  it("starts over with the edits made since when nothing was done", async () => {
    const row = openStored();
    backend.fates = ["collision", "collision"];
    await press("Submit");
    await press("Submit");
    await screen.findByText(/Somebody else was saving at the same moment/);
    await type(/Phone/, "2");
    await press("Try again");
    await waitFor(() => expect(row).toMatchObject({ phone: "2", docstatus: 1 }));
  });

  it("posts the reason of a cancellation once, also when that answer gets lost", async () => {
    const row = openStored(1);
    backend.fates = ["lost", undefined, "lost"];
    await press("Cancel");
    await user.type(screen.getByLabelText(/Reason/), "Duplicate");
    await press("Cancel document");
    await screen.findByText(UNANSWERED);
    await press("Try again");
    await waitFor(() => expect(row.docstatus).toBe(2));
    await waitFor(() => expect(backend.writes).toBe(4));
    expect(backend.comments).toEqual(["Duplicate"]);
  });
});

describe("a company that is suspended before the answer is found", () => {
  /** The app's own notice says that it is suspended; the form has nothing to add. */
  async function waitForSuspension(): Promise<void> {
    await waitFor(() => expect(screen.queryByText(UNANSWERED)).not.toBeInTheDocument());
    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
  }

  async function reopen(): Promise<void> {
    server.use(
      ...new FakeAuthSidecar({ signedIn: true }).handlers(),
      http.get("/api/v1/me", () => HttpResponse.json({ user_id: "user-1", tenant_id: "tenant-1" })),
    );
    await act(() => refreshAccessToken());
  }

  afterEach(() => act(endSession));

  it("leaves the question open, and the record is created once after it is reopened", async () => {
    open(null);
    await type(/Customer name/, "Acme");
    backend.fates = ["lost", "suspended"];
    await press("Save");
    await screen.findByText(UNANSWERED);
    await press("Try again");
    await waitForSuspension();
    expect(await field(/Customer name/)).toHaveValue("Acme");

    await reopen();
    await screen.findByText(UNANSWERED);
    await press("Try again");
    await waitFor(() => expect(screen.getByTestId("place")).toHaveTextContent("/rec-1"));
    expect(backend.rows).toHaveLength(1);
  });

  it("does not make a colleague's change of one's own", async () => {
    const row = openStored();
    await type(/Phone/, "2");
    backend.fates = ["lost", "suspended"];
    await press("Save");
    await screen.findByText(UNANSWERED);
    await press("Try again");
    await waitForSuspension();
    await type(/Customer name/, "Acme Ltd");
    await reopen();
    await loadAgain();
    expect(screen.queryByText(CONFLICT)).not.toBeInTheDocument();
    await press("Save");
    await waitFor(() => expect(row).toMatchObject({ customer_name: "Acme Ltd", phone: "2" }));
  });

  it("lets one ask what became of an action", async () => {
    const row = openStored();
    backend.fates = ["lost", "suspended"];
    await press("Submit");
    await press("Submit");
    await screen.findByText(UNANSWERED);
    await press("Try again");
    await waitForSuspension();
    expect(await field(/Phone/)).toHaveAttribute("readonly");
    await reopen();
    await press("Try again");
    expect(await screen.findByTitle("Document state: Submitted")).toBeInTheDocument();
    expect(row.version).toBe(3);
  });

  it("finds out about a save although the form can't be changed any more", async () => {
    const row = openStored();
    await type(/Phone/, "2");
    backend.fates = ["lost", "suspended"];
    await press("Save");
    await screen.findByText(UNANSWERED);
    await press("Try again");
    await waitForSuspension();
    backend.noWrite = "role";
    await reopen();
    await loadAgain();
    await waitFor(async () => expect(await field(/Phone/)).toHaveAttribute("readonly"));
    await press("Try again");
    await waitFor(() => expect(screen.queryByText(UNANSWERED)).not.toBeInTheDocument());
    expect(await field(/Phone/)).toHaveValue("2");
    expect(row).toMatchObject({ phone: "2", version: 3 });
  });

  it("asks once more when that question itself meets the suspension", async () => {
    const row = openStored();
    await type(/Phone/, "2");
    backend.fates = ["lost", "suspended"];
    await press("Save");
    await screen.findByText(UNANSWERED);
    backend.noWrite = "role";
    await loadAgain();
    await waitFor(async () => expect(await field(/Phone/)).toHaveAttribute("readonly"));
    await press("Try again");
    await waitForSuspension();
    await reopen();
    await screen.findByText(UNANSWERED);
    await press("Try again");
    await waitFor(() => expect(screen.queryByText(UNANSWERED)).not.toBeInTheDocument());
    expect(row).toMatchObject({ phone: "2", version: 3 });
  });

  it("keeps what was typed since when only that meets the suspension", async () => {
    const row = openStored();
    await type(/Phone/, "2");
    backend.fates = ["lost"];
    await press("Save");
    await screen.findByText(UNANSWERED);
    await type(/Customer name/, "Acme Ltd");
    // The change with the key of the first, the first again, and the rest.
    backend.fates = [undefined, undefined, "suspended"];
    await press("Save");
    await waitForSuspension();
    expect(backend.fates).toEqual([]);
    expect(row).toMatchObject({ customer_name: "Acme", phone: "2" });
    await reopen();
    await loadAgain();
    expect(screen.queryByText(CONFLICT)).not.toBeInTheDocument();
    expect(await field(/Customer name/)).toHaveValue("Acme Ltd");
    await press("Save");
    await waitFor(() => expect(row).toMatchObject({ customer_name: "Acme Ltd", phone: "2" }));
  });

  it("says that a new record is there although its last change isn't", async () => {
    open(null);
    await type(/Customer name/, "Acme");
    backend.fates = ["lost"];
    await press("Save");
    await screen.findByText(UNANSWERED);
    await type(/Phone/, "2");
    backend.fates = [undefined, undefined, "suspended"];
    await press("Save");
    await waitForSuspension();
    expect(backend.fates).toEqual([]);
    // Whoever discards the form now would otherwise not know of the record.
    expect(useUiStore.getState().toasts).toMatchObject([{ stays: true }]);
    await reopen();
    await press("Save");
    await waitFor(() => expect(screen.getByTestId("place")).toHaveTextContent("/rec-1"));
    expect(backend.rows).toMatchObject([{ customer_name: "Acme", phone: "2" }]);
  });

  it("locks nothing when the action never got that far", async () => {
    const row = openStored();
    backend.fates = ["suspended"];
    await press("Submit");
    await press("Submit");
    await waitForSuspension();
    await reopen();
    expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
    await type(/Phone/, "2");
    await press("Submit");
    await press("Submit");
    await waitFor(() => expect(row).toMatchObject({ phone: "2", docstatus: 1 }));
  });
});
