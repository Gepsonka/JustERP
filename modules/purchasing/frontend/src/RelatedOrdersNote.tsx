import { recordDocField, useI18n, type RecordActionSlotProps } from "@justerp/engine";
import { useEffect, useState, type JSX } from "react";
import { relatedOrders, type RelatedOrders } from "./purchasingApi.js";

/** How far back the approver sees the supplier's other orders. */
const DAYS = 30;

/**
 * What else goes to this supplier, shown while an order waits for approval
 * (issue #426): a purchase split into several orders below the limit is
 * allowed, but the approver should see it. Renders nothing when there is
 * nothing to see, or when the list cannot be read.
 */
export function RelatedOrdersNote(props: RecordActionSlotProps): JSX.Element | null {
  const { t, language } = useI18n();
  const [related, setRelated] = useState<RelatedOrders | null>(null);
  const supplier = recordDocField(props.doc, "supplier");
  const orderId = props.workflowState === "Pending Approval" ? props.documentId : undefined;

  useEffect(() => {
    if (orderId === undefined || supplier === null) return;
    let current = true;
    const since = new Date(Date.now() - DAYS * 24 * 60 * 60 * 1000);
    relatedOrders(orderId, supplier, since).then(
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
  }, [orderId, supplier]);

  if (orderId === undefined || related === null || related.count === 0) return null;
  const total = new Intl.NumberFormat(language, {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(related.cents / 100);
  return (
    <p role="note" className="basis-full text-sm text-muted-foreground">
      {t("purchasing.related.summary", {
        count: related.count,
        shown: `${related.count}${related.more ? "+" : ""}`,
        days: DAYS,
        total: `${total}${related.more ? "+" : ""}`,
      })}
    </p>
  );
}
