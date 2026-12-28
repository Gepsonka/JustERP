import { I18nProvider, useI18n } from "@justerp/engine";
import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";

function Roles() {
  const { roleLabel } = useI18n();
  return <p>{["Tenant Admin", "Stock User", "Head of Milk"].map(roleLabel).join(", ")}</p>;
}

it("names roles by the kernel's texts, by the server's, or as typed", () => {
  render(
    <I18nProvider
      initialLanguage="hu"
      initialMessages={{ "roles.Tenant Admin": "Bérlői adminisztrátor" }}
      extra={{ "roles.Stock User": "Raktáros" }}
    >
      <Roles />
    </I18nProvider>,
  );
  expect(screen.getByText("Bérlői adminisztrátor, Raktáros, Head of Milk")).toBeInTheDocument();
});
