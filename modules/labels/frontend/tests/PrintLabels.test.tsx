import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from "vitest";
import { PrintLabelsFormAction, PrintLabelsToolbar } from "../src/PrintLabelsButton.js";
import {
  PREVIEW,
  ROLL,
  Refusal,
  SHEET,
  TEMPLATE,
  features,
  phone,
  serve,
  show,
  type Api,
} from "./testkit.js";

const API = "/api/v1/m/labels";
const ROWS = [
  { document_id: "a", row_id: null, title: "Screw", copies: 1 },
  { document_id: "b", row_id: null, title: "Nail", copies: 3 },
];
const JOB = { id: "job", status: "queued", error: null };

function api(changes: Api = {}): Api {
  return {
    [`GET ${API}/templates`]: [TEMPLATE],
    "GET /api/v1/resource/labels.LabelStock": { items: [ROLL, SHEET] },
    [`POST ${API}/rows`]: { rows: ROWS, max_copies: 1000, max_labels: 5000 },
    [`POST ${API}/preview`]: PREVIEW,
    [`POST ${API}/jobs`]: JOB,
    [`GET ${API}/jobs/job`]: { ...JOB, status: "done" },
    [`GET ${API}/jobs/job/file`]: { url: "https://files.test/labels.pdf", filename: "labels.pdf" },
    ...changes,
  };
}

let click: MockInstance<() => void>;

beforeEach(() => {
  features("labels.print");
  localStorage.clear();
  click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
});

afterEach(() => {
  click.mockRestore();
  vi.unstubAllGlobals();
});

async function openList(): Promise<ReturnType<typeof userEvent.setup>> {
  const user = userEvent.setup();
  show(
    <PrintLabelsToolbar
      entity="stock.Item"
      filters={{ field: "code", op: "like", value: "S%" }}
      orderBy="-code"
    />,
  );
  await user.click(await screen.findByRole("button", { name: "Print labels" }));
  await screen.findByRole("img", { name: /Preview of the label/ });
  return user;
}

/** It says so, and pressing it asks the server nothing. */
function expectUnusable(button: HTMLElement): void {
  expect(button).toHaveAttribute("aria-disabled", "true");
  const before = vi.mocked(fetch).mock.calls.length;
  fireEvent.click(button);
  expect(vi.mocked(fetch).mock.calls).toHaveLength(before);
}

async function choose(
  user: ReturnType<typeof userEvent.setup>,
  field: string,
  option: string,
): Promise<void> {
  await user.click(screen.getByRole("combobox", { name: field }));
  await user.click(await screen.findByRole("option", { name: option }));
}

describe("print labels", () => {
  it("prints the filtered list with a quantity per row and downloads the file", async () => {
    const calls = serve(api());
    const user = await openList();
    expect(calls.find((call) => call.path === `${API}/rows`)?.body).toEqual({
      entity: "stock.Item",
      template: "stock.item",
      filters: '{"field":"code","op":"like","value":"S%"}',
      order_by: "-code",
    });
    expect(screen.getByText("4 labels")).toBeInTheDocument();
    const screw = screen.getByRole("spinbutton", { name: "Copies of Screw" });
    await user.clear(screw);
    await user.type(screw, "5");
    await user.click(screen.getByRole("button", { name: "Print" }));
    await waitFor(() => expect(click).toHaveBeenCalledTimes(1));
    expect(calls.find((call) => call.path === `${API}/jobs`)?.body).toEqual({
      entity: "stock.Item",
      template: "stock.item",
      stock_id: "roll",
      format: "pdf",
      dpi: null,
      start: 1,
      rows: [
        { document_id: "a", row_id: null, copies: 5 },
        { document_id: "b", row_id: null, copies: 3 },
      ],
    });
    expect(screen.getByRole("status")).toHaveTextContent("The labels are ready");
  });

  it("leaves out rows without copies", async () => {
    const calls = serve(api());
    const user = await openList();
    await user.clear(screen.getByRole("spinbutton", { name: "Copies of Screw" }));
    await user.click(screen.getByRole("button", { name: "Print" }));
    await waitFor(() =>
      expect(calls.find((call) => call.path === `${API}/jobs`)?.body.rows).toEqual([
        { document_id: "b", row_id: null, copies: 3 },
      ]),
    );
  });

  it("starts a used sheet at the chosen label and offers no ZPL for sheets", async () => {
    const calls = serve(api());
    const user = await openList();
    await choose(user, "Output", "ZPL, 203 dpi");
    await choose(user, "Label size", "A4, 6 labels");
    expect(screen.getByRole("combobox", { name: "Output" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Start at label 4" }));
    await user.click(screen.getByRole("button", { name: "Print" }));
    await waitFor(() =>
      expect(calls.find((call) => call.path === `${API}/jobs`)?.body).toMatchObject({
        stock_id: "sheet",
        format: "pdf",
        start: 4,
      }),
    );
  });

  it("takes the first free label as a number, within the sheet", async () => {
    phone();
    const calls = serve(api());
    const user = await openList();
    await choose(user, "Label size", "A4, 6 labels");
    // Nothing to hit with a finger in the drawing.
    expect(screen.queryByRole("button", { name: /Start at label/ })).not.toBeInTheDocument();
    const start = screen.getByRole("textbox", { name: "First free label" });
    await user.clear(start);
    expect(start).toHaveValue("");
    await user.type(start, "5");
    await user.click(screen.getByRole("button", { name: "Print" }));
    await waitFor(() =>
      expect(calls.find((call) => call.path === `${API}/jobs`)?.body.start).toBe(5),
    );
    await user.clear(start);
    await user.type(start, "9");
    expect(start).toHaveValue("6");
  });

  it("starts at the first label again on another size", async () => {
    const other = { ...SHEET, id: "other", title: "A4, 8 labels", rows: 4 };
    const calls = serve(
      api({ "GET /api/v1/resource/labels.LabelStock": { items: [SHEET, other] } }),
    );
    const user = await openList();
    await user.click(screen.getByRole("button", { name: "Start at label 4" }));
    await choose(user, "Label size", "A4, 8 labels");
    await user.click(screen.getByRole("button", { name: "Print" }));
    await waitFor(() =>
      expect(calls.find((call) => call.path === `${API}/jobs`)?.body).toMatchObject({
        stock_id: "other",
        start: 1,
      }),
    );
  });

  it("keeps the copies of a row within the limit, and its box empty for none", async () => {
    serve(api({ [`POST ${API}/rows`]: { rows: ROWS, max_copies: 20, max_labels: 5000 } }));
    const user = await openList();
    const screw = screen.getByRole("spinbutton", { name: "Copies of Screw" });
    await user.clear(screw);
    expect(screw).toHaveValue(null);
    await user.type(screw, "21");
    expect(screw).toHaveValue(20);
    const all = screen.getByRole("textbox", { name: "Copies of each" });
    await user.type(all, "50");
    expect(screen.getByText("40 labels")).toBeInTheDocument();
  });

  it("downloads the finished file again on demand", async () => {
    const calls = serve(api());
    const user = await openList();
    await user.click(screen.getByRole("button", { name: "Print" }));
    await waitFor(() => expect(click).toHaveBeenCalledTimes(1));
    await user.click(await screen.findByRole("button", { name: "Download" }));
    await waitFor(() => expect(click).toHaveBeenCalledTimes(2));
    expect(calls.filter((call) => call.path === `${API}/jobs`)).toHaveLength(1);
  });

  it("keeps the focus on Print, and gives it back when it closes", async () => {
    let answer: () => void = () => undefined;
    const answered = new Promise<void>((resolve) => {
      answer = resolve;
    });
    const calls = serve(api({ [`POST ${API}/jobs`]: () => answered.then(() => JOB) }));
    const user = await openList();
    const print = screen.getByRole("button", { name: "Print" });
    await user.click(print);
    expect(print).toHaveAttribute("aria-disabled", "true");
    expect(print).toHaveFocus();
    await user.keyboard("{Enter}");
    answer();
    await waitFor(() => expect(click).toHaveBeenCalled());
    expect(calls.filter((call) => call.path === `${API}/jobs`)).toHaveLength(1);
    expect(screen.getByRole("button", { name: "Print again" })).toHaveFocus();
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.getByRole("button", { name: "Print labels" })).toHaveFocus());
  });

  it("says that it is too early while personal data is being anonymized", async () => {
    const refused = new Refusal(409, "the server's words", { reason: "anonymizing" });
    serve(api({ [`POST ${API}/jobs`]: refused }));
    const user = await openList();
    await user.click(screen.getByRole("button", { name: "Print" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /^Personal data is being anonymized/,
    );
  });

  it("does not print while a label has an error", async () => {
    const issue = { level: "error", element: "ean", row: 1 };
    serve(
      api({
        [`POST ${API}/preview`]: {
          ...PREVIEW,
          issues: [{ ...issue, code: "ean13_digits", params: { value: "12" } }],
        },
      }),
    );
    await openList();
    const problems = screen.getByRole("list", { name: "Problems" });
    expect(within(problems).getByText(/An EAN-13 code has 13 digits, not “12”/)).toBeVisible();
    expect(within(problems).getByRole("button", { name: "Nail:" })).toBeVisible();
    expectUnusable(screen.getByRole("button", { name: "Print" }));
  });

  it("does not print more labels than allowed", async () => {
    serve(api({ [`POST ${API}/rows`]: { rows: ROWS, max_copies: 1000, max_labels: 3 } }));
    await openList();
    expect(screen.getByText(/4 labels are too many: at most 3/)).toBeVisible();
    expectUnusable(screen.getByRole("button", { name: "Print" }));
  });

  it("says when the job failed and downloads nothing", async () => {
    serve(api({ [`GET ${API}/jobs/job`]: { ...JOB, status: "failed", error: "no_file" } }));
    const user = await openList();
    await user.click(screen.getByRole("button", { name: "Print" }));
    expect(
      await screen.findByText(/could not be made. Making or storing the file failed/),
    ).toBeVisible();
    expect(click).not.toHaveBeenCalled();
  });

  it("stops asking after a while, says so, and asks again when told to", async () => {
    const calls = serve(api({ [`GET ${API}/jobs/job`]: JOB }));
    const asked = (): number => calls.filter((call) => call.path === `${API}/jobs/job`).length;
    await openList();
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      fireEvent.click(screen.getByRole("button", { name: "Print" }));
      await act(() => vi.advanceTimersByTimeAsync(30_000));
      expect(screen.getByRole("status")).toHaveTextContent("Waiting for the label service");
      await act(() => vi.advanceTimersByTimeAsync(120_000));
      expect(screen.getByRole("status")).toHaveTextContent("takes longer than usual");
      const before = asked();
      await act(() => vi.advanceTimersByTimeAsync(60_000));
      expect(asked()).toBe(before);
      fireEvent.click(screen.getByRole("button", { name: "Check again" }));
      await act(() => vi.advanceTimersByTimeAsync(10_000));
      expect(asked()).toBeGreaterThan(before + 5);
    } finally {
      vi.useRealTimers();
    }
  });

  it("shows why the rows cannot be listed", async () => {
    serve(api({ [`POST ${API}/rows`]: new Refusal(400, "Narrow the list") }));
    const user = userEvent.setup();
    show(<PrintLabelsFormAction entity="stock.Item" documentId="a" />);
    await user.click(await screen.findByRole("button", { name: "Print labels" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Narrow the list");
  });

  it("starts with the stock and output used last", async () => {
    localStorage.setItem("justerp.labels.print", '{"stock":"sheet","output":"zpl300"}');
    serve(api());
    const user = await openList();
    expect(screen.getByRole("combobox", { name: "Label size" })).toHaveTextContent("A4");
    await choose(user, "Label size", "50 x 30 mm");
    expect(screen.getByRole("combobox", { name: "Output" })).toHaveTextContent("ZPL, 300 dpi");
  });

  it.each([
    ["no template exists", []],
    ["the only template is disabled", [{ ...TEMPLATE, disabled: true }]],
    ["the person may not print", [{ ...TEMPLATE, can_print: false }]],
  ])("offers nothing when %s", async (_, templates) => {
    const calls = serve(api({ [`GET ${API}/templates`]: templates }));
    show(<PrintLabelsFormAction entity="stock.Item" documentId="a" />);
    await waitFor(() => expect(calls).toHaveLength(1));
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("asks nothing while files cannot be stored", () => {
    features();
    const calls = serve(api());
    show(<PrintLabelsFormAction entity="stock.Item" documentId="a" />);
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    expect(calls).toHaveLength(0);
  });
});
