import { formatCurrency, useI18n, type RecordActionSlotProps } from "@justerp/engine";
import { useEffect, useState, type JSX } from "react";
import { relatedOrders, type RelatedOrders } from "./purchasingApi.js";

/**
 * What else goes to this supplier, shown while an order waits for approval
 * (issue #426): a purchase split into several orders below the limit is
 * allowed, but the approver should see it, or read that they cannot. Renders
 * nothing when there are no other orders, or when the request fails.
 */
export function RelatedOrdersNote(props: RecordActionSlotProps): JSX.Element | null {
  const { t, language } = useI18n();
  const [related, setRelated] = useState<RelatedOrders | null>(null);
  const orderId = props.workflowState === "Pending Approval" ? props.documentId : undefined;

  useEffect(() => {
    if (orderId === undefined) return;
    let current = true;
    relatedOrders(orderId).then(
      (found) => {
        if (current) setRelated(found);
      },
      () => {
        if (current) setRelated(null);
      },
    );
    return () => {
      current = false;
    };
  }, [orderId]);

  if (orderId === undefined || related === null || related.count === 0) return null;
  return (
    <p role="note" className="basis-full text-sm text-muted-foreground">
      {summary(related, t, language)}
    </p>
  );
}

function summary(
  related: RelatedOrders,
  t: ReturnType<typeof useI18n>["t"],
  language: string,
): string {
  if (related.count === null) return t("purchasing.related.unavailable");
  const more = related.more ? "+" : "";
  const values = {
    count: related.count,
    shown: `${related.count}${more}`,
    days: related.days,
  };
  if (related.total === null) return t("purchasing.related.no_total", values);
  const total = `${formatCurrency(related.total, related.currency, language)}${more}`;
  return t("purchasing.related.summary", { ...values, total });
}
