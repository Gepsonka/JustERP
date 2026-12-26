import { I18nProvider } from "@justerp/engine";
import { cleanup, render, screen } from "@testing-library/react";
import type { JSX } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AnonymizationWizard } from "../src/AnonymizationWizard.js";
import { ExportList } from "../src/ExportList.js";
import "../src/index.js";
import { SubjectRequest } from "../src/SubjectRequest.js";
import { mockApi } from "./server.js";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("a member without the Tenant Admin role", () => {
  it.each<[string, () => JSX.Element]>([
    ["exports", ExportList],
    ["anonymization", AnonymizationWizard],
    ["subject request", SubjectRequest],
  ])("sees only the server's refusal on the %s page", async (_name, Page) => {
    mockApi(() => Response.json({ detail: "Requires the Tenant Admin role" }, { status: 403 }));
    const { container } = render(
      <I18nProvider initialLanguage="en">
        <Page />
      </I18nProvider>,
    );
    expect(await screen.findByRole("alert")).toHaveTextContent("Requires the Tenant Admin role");
    expect(container.querySelectorAll("button, input, ol")).toHaveLength(0);
    expect(container.textContent).toBe("Requires the Tenant Admin role");
  });
});
