-- Purchasing numeric defaults (issue #49): server-filled money columns
-- go nullable so the write path stores NULL (never a client zero) until
-- the order hooks compute the values in the same transaction.
--
-- Forward-only: 0001 made these `not null default 0`, which fights the
-- write model — omitted numerics dump as explicit NULLs (bypassing the
-- column default), and integer metadata defaults trip Pydantic
-- serializer warnings. The hooks stamp zeros where clients read them
-- (`rate`, `tax_rate`, `received_qty`) and compute the rest, so no
-- committed row ever shows NULL.

alter table purchasing.purchase_order
  alter column subtotal drop not null,
  alter column subtotal drop default,
  alter column tax_total drop not null,
  alter column tax_total drop default,
  alter column grand_total drop not null,
  alter column grand_total drop default,
  alter column approval_cents drop not null,
  alter column approval_cents drop default;

alter table purchasing.purchase_order_line
  alter column rate drop not null,
  alter column rate drop default,
  alter column tax_rate drop not null,
  alter column tax_rate drop default,
  alter column amount drop not null,
  alter column amount drop default,
  alter column received_qty drop not null,
  alter column received_qty drop default;

alter table purchasing.purchase_receipt_line
  alter column rate drop not null,
  alter column rate drop default;
