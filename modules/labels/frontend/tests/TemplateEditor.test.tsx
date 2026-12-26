import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { newDefinition } from "../src/definition.js";
import { TemplateEditorPage } from "../src/TemplateEditorPage.js";
import { TemplatesPage } from "../src/TemplatesPage.js";
import {
  PREVIEW,
  ROLL,
  Refusal,
  SHEET,
  TEMPLATE,
  serve,
  show,
  type Api,
  type Call,
} from "./testkit.js";

const API = "/api/v1/m/labels";
const DETAIL = {
  ...TEMPLATE,
  definition: newDefinition(),
  row_id: null,
  version: null,
  orphans: [],
};
const FIELDS = {
  tables: [{ path: "lines", label: "Lines", type: "table" }],
  fields: [
    { path: "doc.name", label: "Number", type: "data" },
    { path: "doc.item_code", label: "Item code", type: "data" },
  ],
};

function api(changes: Api = {}): Api {
  return {
    [`GET ${API}/templates`]: [TEMPLATE],
    [`GET ${API}/templates/stock.item`]: DETAIL,
    [`GET ${API}/entities`]: [{ key: "stock.Item", label: "Item" }],
    [`GET ${API}/fields`]: FIELDS,
    "GET /api/v1/resource/labels.LabelStock": { items: [ROLL, SHEET] },
    [`POST ${API}/templates/preview`]: PREVIEW,
    [`PUT ${API}/templates/stock.item`]: { ...DETAIL, changed: true, row_id: "r", version: 1 },
    [`POST ${API}/templates`]: { ...DETAIL, key: "own", shipped: false, version: 1 },
    [`GET ${API}/templates/own`]: { ...DETAIL, key: "own", shipped: false, version: 1 },
    ...changes,
  };
}

afterEach(() => vi.unstubAllGlobals());

const lastBody = (calls: Call[], method: string, path: string): Record<string, unknown> =>
  calls.filter((call) => call.method === method && call.path.split("?")[0] === path).at(-1)?.body ??
  {};

async function openEditor(key = "stock.item"): Promise<ReturnType<typeof userEvent.setup>> {
  const user = userEvent.setup();
  show(<TemplateEditorPage />, `/labels/templates/${key}`, "/labels/templates/:templateKey");
  await screen.findByRole("img", { name: /Preview of the label/ });
  return user;
}

describe("label template editor", () => {
  it("draws the unsaved label again after a change and saves it", async () => {
    const calls = serve(api());
    const user = await openEditor();
    const size = screen.getByRole("textbox", { name: "Font size (pt)" });
    await user.clear(size);
    await user.type(size, "14");
    await user.tab();
    await waitFor(() =>
      expect(lastBody(calls, "POST", `${API}/templates/preview`)).toMatchObject({
        definition: { elements: [{ font_size: 14 }] },
        stock_id: "roll",
      }),
    );
    expect(screen.getByText("Unsaved changes")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(lastBody(calls, "PUT", `${API}/templates/stock.item`)).toMatchObject({
        definition: { elements: [{ font_size: 14 }], sizes: {} },
        version: null,
      }),
    );
  });

  it("has something to save only after a change", async () => {
    const calls = serve(api());
    const user = await openEditor();
    const save = screen.getByRole("button", { name: "Save" });
    expect(save).toBeDisabled();
    const bold = screen.getByRole("checkbox", { name: "Bold" });
    await user.click(bold);
    expect(save).toBeEnabled();
    await user.click(save);
    expect(await screen.findByText("Saved")).toBeVisible();
    expect(save).toBeDisabled();
    expect(calls.filter((call) => call.method === "PUT")).toHaveLength(1);
  });

  it("changes one label size only when asked to", async () => {
    const calls = serve(api());
    const user = await openEditor();
    await user.click(screen.getByRole("checkbox", { name: "Change only the 50 x 30 mm label" }));
    const size = screen.getByRole("textbox", { name: "Font size (pt)" });
    await user.clear(size);
    await user.type(size, "7");
    await user.tab();
    expect(await screen.findByText("Differs on this size")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(lastBody(calls, "PUT", `${API}/templates/stock.item`)).toMatchObject({
        definition: {
          elements: [{ font_size: 10 }],
          sizes: { "50x30": { field_1: { font_size: 7 } } },
        },
      }),
    );
  });

  it("adds a barcode of a field chosen by its name", async () => {
    const calls = serve(api());
    const user = await openEditor();
    await user.click(screen.getByRole("button", { name: "Barcode" }));
    await user.click(screen.getByRole("button", { name: "Choose a field for Value" }));
    await user.click(await screen.findByRole("option", { name: "Item code" }));
    await waitFor(() =>
      expect(lastBody(calls, "POST", `${API}/templates/preview`)).toMatchObject({
        definition: {
          elements: [{}, { id: "barcode_1", type: "barcode", value: "doc.item_code" }],
        },
      }),
    );
  });

  it("makes a new template and opens it", async () => {
    const calls = serve(api());
    const user = userEvent.setup();
    show(<TemplateEditorPage />, "/labels/templates/new", "/labels/templates/:templateKey");
    await user.type(await screen.findByRole("textbox", { name: "Title" }), "Shelf");
    await user.click(screen.getByRole("combobox", { name: "Label for" }));
    await user.click(await screen.findByRole("option", { name: "Item" }));
    await screen.findByRole("img", { name: /Preview of the label/ });
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(screen.getByLabelText("address")).toHaveTextContent("/labels/templates/own"),
    );
    expect(lastBody(calls, "POST", `${API}/templates`)).toMatchObject({
      title: "Shelf",
      entity: "stock.Item",
      version: null,
    });
  });

  it("asks before unsaved work is left, not after saving", async () => {
    serve(api());
    const user = await openEditor();
    await user.click(screen.getByRole("checkbox", { name: "Bold" }));
    const back = screen.getByRole("link", { name: "Label templates" });
    await user.click(back);
    expect(await screen.findByText("Leave without saving?")).toBeVisible();
    expect(screen.getByLabelText("address")).toHaveTextContent("/labels/templates/stock.item");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await screen.findByText("Saved");
    await user.click(back);
    await waitFor(() =>
      expect(screen.getByLabelText("address").textContent).toBe("/labels/templates"),
    );
  });

  it("keeps what was typed while a new template was being saved", async () => {
    let answer: () => void = () => undefined;
    const answered = new Promise<void>((resolve) => {
      answer = resolve;
    });
    const made = { ...DETAIL, key: "own", shipped: false, version: 1 };
    const calls = serve(
      api({
        [`POST ${API}/templates`]: () => answered.then(() => made),
        [`PUT ${API}/templates/own`]: { ...made, version: 2 },
      }),
    );
    const user = userEvent.setup();
    show(
      <TemplateEditorPage />,
      "/labels/templates/new?from=stock.item",
      "/labels/templates/:templateKey",
    );
    const title = await screen.findByRole("textbox", { name: "Title" });
    await user.clear(title);
    await user.type(title, "B");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await user.type(title, "C");
    answer();
    const save = screen.getByRole("button", { name: "Save" });
    await waitFor(() => expect(save).toBeEnabled());
    expect(title).toHaveValue("BC");
    await user.click(save);
    await waitFor(() =>
      expect(screen.getByLabelText("address").textContent).toBe("/labels/templates/own"),
    );
    // The second save changes the template that the first one made.
    expect(lastBody(calls, "PUT", `${API}/templates/own`)).toMatchObject({
      title: "BC",
      version: 1,
    });
  });

  it("names the element a problem belongs to", async () => {
    const issue = { level: "warning", element: "field_1", row: null };
    serve(
      api({
        [`POST ${API}/templates/preview`]: {
          ...PREVIEW,
          issues: [{ ...issue, code: "overflow", params: { text: "Long name" } }],
        },
      }),
    );
    await openEditor();
    const problems = screen.getByRole("list", { name: "Problems" });
    expect(problems).toHaveTextContent("Number: The text does not fit: “Long name”");
  });

  it("keeps the work and shows the reason when saving is refused", async () => {
    serve(api({ [`PUT ${API}/templates/stock.item`]: new Refusal(409, "Changed meanwhile") }));
    const user = await openEditor();
    await user.click(screen.getByRole("button", { name: "Text" }));
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Changed meanwhile");
    expect(screen.getByText("Unsaved changes")).toBeVisible();
  });
});

describe("label templates", () => {
  it("resets a changed template after a question", async () => {
    const changed = { ...DETAIL, changed: true, row_id: "r", version: 4 };
    const calls = serve(
      api({
        [`GET ${API}/templates`]: [{ ...TEMPLATE, changed: true }],
        [`GET ${API}/templates/stock.item`]: changed,
        "DELETE /api/v1/resource/labels.LabelTemplate/r": {},
      }),
    );
    const user = userEvent.setup();
    show(<TemplatesPage />, "/", "*", "hu");
    await user.click(await screen.findByRole("button", { name: "Cikkcímke visszaállítása" }));
    const question = await screen.findByRole("alertdialog");
    expect(calls.some((call) => call.method === "DELETE")).toBe(false);
    await user.click(within(question).getByRole("button", { name: "Visszaállítás" }));
    await waitFor(() =>
      expect(calls.find((call) => call.method === "DELETE")?.body).toEqual({ version: 4 }),
    );
  });

  it("offers no reset for an unchanged one", async () => {
    serve(api());
    show(<TemplatesPage />);
    expect(await screen.findByRole("link", { name: "Item label" })).toBeVisible();
    expect(screen.queryByRole("button", { name: /Reset/ })).not.toBeInTheDocument();
  });
});
