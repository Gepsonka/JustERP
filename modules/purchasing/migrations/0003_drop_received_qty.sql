-- Purchasing received tracking (issue #49): drop the order line
-- `received_qty` column — the kernel's child lifecycle rule
-- (`erp_core.kernel.document_guards`) freezes every child row once its
-- parent submits, so no write path can move per-line quantities on an
-- approved order.
--
-- Received quantities are tracked instead as the live aggregate over
-- submitted receipts (ordered minus received, per order line), read by
-- `make-receipt` and enforced by the receipt submit/cancel hooks under
-- a per-order row lock. Nothing stored means nothing to go stale:
-- partial receipts, cancellations and concurrent submits all read the
-- same source of truth.
--
-- Forward-only: 0001 added the column, 0002 relaxed it; no released
-- tenant ever carried values (the module is new in this branch).

alter table purchasing.purchase_order_line drop column if exists received_qty;
