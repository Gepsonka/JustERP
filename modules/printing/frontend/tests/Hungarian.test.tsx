/** The print log and the list of print formats in Hungarian (#642). */
import { I18nProvider } from "@justerp/engine";
import { render, screen } from "@testing-library/react";
import type { JSX } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { PrintFormatList } from "../src/PrintFormatList.js";
import { PrintLogList } from "../src/PrintLogList.js";
// Registers the module's texts, as the app does.
import "../src/index.js";

afterEach(() => {
  vi.unstubAllGlobals();
});

function show(screenUnderTest: JSX.Element, answer: unknown, status = 200): void {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify(answer), { status })),
  );
  render(
    <MemoryRouter>
      <I18nProvider initialLanguage="hu">{screenUnderTest}</I18nProvider>
    </MemoryRouter>,
  );
}

it("has the print log in Hungarian", async () => {
  show(<PrintLogList />, [
    {
      id: "log-1",
      entity: "crm.Customer",
      document_id: "doc-1",
      format_id: "fmt-1",
      format_version: 2,
      output_kind: "email",
      requested_by: "user-1",
      created_at: "2026-01-01T23:30:00+00:00",
    },
  ]);
  expect(await screen.findByText("Nyomtatási napló")).toBeInTheDocument();
  expect(screen.getByText("Legutóbbi nyomtatások")).toBeInTheDocument();
  expect(screen.getByText("2. formátumváltozat")).toBeInTheDocument();
  expect(screen.getByText("E-mail")).toBeInTheDocument();
});

it("has a Hungarian text for every kind of print", async () => {
  show(
    <PrintLogList />,
    ["pdf", "html", "email"].map((kind) => ({
      id: kind,
      entity: "crm.Customer",
      document_id: "doc-1",
      format_id: "fmt-1",
      format_version: 1,
      output_kind: kind,
      requested_by: "user-1",
      created_at: "2026-01-01T23:30:00+00:00",
    })),
  );
  for (const text of ["PDF", "HTML", "E-mail"]) {
    expect(await screen.findByText(text)).toBeInTheDocument();
  }
});

it("says in Hungarian that there is nothing yet", async () => {
  show(<PrintFormatList />, []);
  expect(await screen.findByText("Még nincs nyomtatási formátum.")).toBeInTheDocument();
  expect(screen.getByText("Nyomtatási formátumok")).toBeInTheDocument();
});
