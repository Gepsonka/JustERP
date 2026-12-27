import { fieldLabel, useI18n, type FieldDef } from "@justerp/engine";
import { formatFieldValue } from "@justerp/ui";
import { type JSX, type ReactNode, useLayoutEffect, useRef } from "react";
import { useWatch } from "react-hook-form";

export interface FormActionBarProps {
  /** Amount kept in view next to the actions, if the document has one. */
  total: FieldDef | undefined;
  children: ReactNode;
}

/** What the pinned bar takes from the page, for what floats above it (AppShell). */
const BAR_HEIGHT = "--form-action-bar";

/**
 * Phone form actions, pinned above the tab bar. The bar is sticky and last
 * in the form, so it takes its own space at the end of the page instead of
 * covering the last field, and it stays behind the on-screen keyboard. On a
 * screen too short for pinned bars it scrolls with the page.
 */
export function FormActionBar({ total, children }: FormActionBarProps): JSX.Element {
  const { t } = useI18n();
  const bar = useRef<HTMLDivElement>(null);
  // Messages appear above the bar, so that Save stays within reach.
  useLayoutEffect(() => {
    const element = bar.current;
    if (element === null) return;
    const page = document.documentElement.style;
    const measure = (): void => page.setProperty(BAR_HEIGHT, `${element.offsetHeight}px`);
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => {
      observer.disconnect();
      page.removeProperty(BAR_HEIGHT);
    };
  }, []);
  return (
    <div
      ref={bar}
      role="group"
      aria-label={t("form.actions.bar")}
      className="sticky bottom-[var(--shell-bottom,0px)] z-20 -mx-4 mt-4 flex [@media(max-height:30rem)]:static flex-col gap-2 border-t border-border bg-card px-4 py-2"
    >
      {total === undefined ? null : <HeadlineTotal field={total} />}
      <div className="flex flex-wrap gap-2 [&>*]:grow [&_button]:h-auto [&_button]:min-w-0 [&_button]:max-w-full [&_button]:whitespace-normal [&>div>button]:w-full">
        {children}
      </div>
    </div>
  );
}

function HeadlineTotal({ field }: { field: FieldDef }): JSX.Element | null {
  const { language, t } = useI18n();
  const [amount, currency] = useWatch({ name: [field.name, "currency_code"] }) as unknown[];
  const text = formatFieldValue(field, amount, {
    locale: language,
    yes: t("ui.value.yes"),
    no: t("ui.value.no"),
    ...(typeof currency === "string" ? { currency } : {}),
  });
  if (text === "") return null;
  return (
    <p className="flex flex-wrap justify-between gap-x-4 text-sm">
      <span className="text-muted-foreground">{fieldLabel(field)}</span>
      <span className="font-semibold tabular-nums">{text}</span>
    </p>
  );
}
