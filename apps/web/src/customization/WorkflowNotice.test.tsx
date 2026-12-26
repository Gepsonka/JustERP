import type { CustomizationItem, EntityMeta } from "@justerp/engine";
import { screen, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import { customerMeta } from "../test/fixtures.js";
import { fakeBackend } from "../test/msw/handlers.js";
import { server } from "../test/msw/server.js";
import { renderWithProviders } from "../test/render.js";
import { OrphanPanel } from "./OrphanPanel.js";
import { WorkflowNotice } from "./WorkflowNotice.js";

const ENTITY = "test.Customer";
const REVISE = { name: "Revise", from: "Rejected", to: "Draft", roles: ["Clerk"] };

function orphan(kind: string, id: string): CustomizationItem {
  return { id, kind, target: ENTITY, payload: {}, orphaned: true, orphan_reason: `${kind} gone` };
}

function show(meta: Partial<EntityMeta>, orphans: CustomizationItem[] = []): void {
  server.use(
    http.get(`/api/v1/meta/${ENTITY}/orphans`, () => HttpResponse.json(orphans)),
    ...fakeBackend(ENTITY, { meta: { ...customerMeta, ...meta }, records: [] }),
  );
  renderWithProviders(
    <>
      <WorkflowNotice entity={ENTITY} />
      <OrphanPanel entity={ENTITY} />
    </>,
  );
}

describe("<WorkflowNotice>", () => {
  it("offers the module's new steps", async () => {
    show({ workflow_offers: [REVISE] });
    const section = await screen.findByRole("region", { name: "Approval workflow" });
    expect(within(section).getByRole("note")).toHaveTextContent(
      "The module now offers Revise: Rejected → Draft. Your own workflow keeps working without it.",
    );
    expect(within(section).getByRole("link")).toHaveAttribute(
      "href",
      `/app/admin/workflows/${ENTITY}`,
    );
  });

  it("says that a broken workflow blocks, and that it is fixed in the designer", async () => {
    show({ workflow_problem: "locks x_gone", workflow_offers: [REVISE] }, [
      orphan("workflow", "w1"),
    ]);
    const section = await screen.findByRole("region", { name: "Approval workflow" });
    const alert = within(section).getByRole("alert");
    expect(alert).toHaveTextContent("Approvals of Customer are blocked");
    expect(alert).toHaveTextContent("locks x_gone");
    expect(section).not.toHaveTextContent("keeps working");
    expect(within(section).getByRole("link")).toBeInTheDocument();
    // Discarding it would take the approvals away.
    expect(await screen.findByText(/No orphaned customizations/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Discard|Re-point/ })).not.toBeInTheDocument();
  });

  it("leaves other customizations to discard or re-point, and is silent itself", async () => {
    show({}, [orphan("view_patch", "v1"), orphan("workflow", "w1")]);
    expect(await screen.findAllByRole("button", { name: /^Discard/ })).toHaveLength(1);
    expect(screen.getByText(/^This patch points/)).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Approval workflow" })).not.toBeInTheDocument();
  });
});
