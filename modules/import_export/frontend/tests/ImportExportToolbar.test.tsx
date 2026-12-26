import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { ImportExportToolbar } from "../src/ImportExportToolbar.js";

afterEach(cleanup);

describe("ImportExportToolbar", () => {
  it("offers export to every reader and import only to who may create", () => {
    const client = new QueryClient();
    const toolbar = (canCreate: boolean) => (
      <QueryClientProvider client={client}>
        <ImportExportToolbar entity="crm.Customer" canCreate={canCreate} />
      </QueryClientProvider>
    );
    const { rerender } = render(toolbar(true));
    expect(screen.getByRole("button", { name: "Import" })).toBeInTheDocument();
    rerender(toolbar(false));
    expect(screen.queryByRole("button", { name: "Import" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Export" })).toBeInTheDocument();
  });
});
