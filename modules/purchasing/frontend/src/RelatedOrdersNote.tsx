import { formatCurrency, useI18n, type RecordActionSlotProps } from "@justerp/engine";
import { useEffect, useState, type JSX } from "react";
import { relatedOrders, type RelatedOrders } from "./purchasingApi.js";

/**
 * What else goes to this supplier, shown while an order waits for approval
 * (issue #426): a purchase split into several orders below the limit is
 * allowed, but the approver should see it. Renders nothing when there is
 * nothing to see, or when the orders cannot be read.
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
  const more = related.more ? "+" : "";
  return (
    <p role="note" className="basis-full text-sm text-muted-foreground">
      {t("purchasing.related.summary", {
        count: related.count,
        shown: `${related.count}${more}`,
        days: related.days,
        total: `${formatCurrency(related.total, related.currency, language)}${more}`,
      })}
    </p>
  );
}
