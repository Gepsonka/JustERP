import type { RecordActionSlotProps } from "@justerp/engine";
import type { JSX } from "react";
import { MakeReceiptButton } from "./MakeReceiptButton.js";
import { MissingLimitNote } from "./MissingLimitNote.js";
import { RelatedOrdersNote } from "./RelatedOrdersNote.js";

/** Everything Purchasing adds to the header of an order's form. */
export function OrderActions(props: RecordActionSlotProps): JSX.Element {
  return (
    <>
      <MissingLimitNote {...props} />
      <RelatedOrdersNote {...props} />
      <MakeReceiptButton {...props} />
    </>
  );
}
