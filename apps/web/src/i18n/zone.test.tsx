/** Texts hold times, so what a screen makes with `t` is made anew in another zone (#642). */
import { I18nProvider, setTimeZone, useI18n } from "@justerp/engine";
import { act, render, screen } from "@testing-library/react";
import { useMemo, type JSX } from "react";
import { afterEach, expect, it } from "vitest";

afterEach(() => setTimeZone(null));

const AT = new Date("2026-07-01T12:00:00Z");

/** Like a column header or a menu that a screen makes once, until `t` changes. */
function Made(): JSX.Element {
  const { t } = useI18n();
  const text = useMemo(() => t("test.at", { at: AT }), [t]);
  return <p>{text}</p>;
}

it("is a new `t` when the zone changes", () => {
  setTimeZone("Europe/Budapest");
  render(
    <I18nProvider initialMessages={{}} extra={{ "test.at": "At {at, time, short}" }}>
      <Made />
    </I18nProvider>,
  );
  expect(screen.getByText(/^At 2:00\sPM$/)).toBeInTheDocument();
  act(() => setTimeZone("Asia/Tokyo"));
  expect(screen.getByText(/^At 9:00\sPM$/)).toBeInTheDocument();
});
