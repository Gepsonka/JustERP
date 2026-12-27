import { useI18n } from "@justerp/engine";
import { Button, cn } from "@justerp/ui";
import type { JSX, ReactNode } from "react";

export interface ListPagerProps {
  /** Records on this page. */
  count: number;
  busy: boolean;
  className?: string;
  /** Left out when there is no such page. */
  onPrevious?: () => void;
  onNext?: () => void;
}

/** Record count and paging buttons below a list. */
export function ListPager({
  count,
  busy,
  className,
  onPrevious,
  onNext,
}: ListPagerProps): JSX.Element {
  const { t } = useI18n();
  return (
    <div className={cn("mt-3 flex flex-wrap items-center justify-between gap-2", className)}>
      <p role="status" className="text-sm text-muted-foreground">
        {t("list.pager.showing", { count })}
      </p>
      <div className="flex items-center gap-2">
        <Button
          type="button"
          variant="outline"
          disabled={onPrevious === undefined || busy}
          onClick={onPrevious}
        >
          {t("list.pager.previous")}
        </Button>
        <Button
          type="button"
          variant="outline"
          disabled={onNext === undefined || busy}
          onClick={onNext}
        >
          {busy ? t("list.pager.loading") : t("list.pager.next")}
        </Button>
      </div>
    </div>
  );
}

/** Floating bar with the number of selected records and what can be done with them. */
export function SelectionBar({
  count,
  onClear,
  children,
}: {
  count: number;
  onClear: () => void;
  /** Buttons for the selected records. */
  children?: ReactNode;
}): JSX.Element {
  const { t } = useI18n();
  return (
    <div className="fixed bottom-4 left-1/2 z-40 flex max-w-[calc(100vw-2rem)] -translate-x-1/2 items-center gap-3 rounded-xl bg-foreground px-4 py-2 text-sm text-card shadow-lg max-md:bottom-[calc(var(--shell-bottom,0px)+0.5rem)]">
      <span role="status">{t("list.selection.count", { count })}</span>
      {children}
      <Button
        type="button"
        variant="ghost"
        size="sm"
        onClick={onClear}
        className="text-card hover:bg-accent hover:text-accent-foreground"
      >
        {t("list.selection.clear")}
      </Button>
    </div>
  );
}
