-- Fix the allocation trigger's FOUND handling (issue #61).
--
-- PL/pgSQL does not update FOUND after EXECUTE ... INTO (it keeps the
-- previous SELECT's value), so a missing/foreign invoice slipped past
-- the guard in 0001. The explicit id check makes an absent invoice a
-- clear refusal whatever the previous statement did. Forward-only:
-- 0001 stays checksummed as applied; this replaces the function.

create or replace function payments.check_payment_allocation()
returns trigger language plpgsql as $$
declare
  v_payment_amount numeric;
  v_payment_currency text;
  v_allocated numeric;
  v_invoice record;
  v_table text;
begin
  select amount, upper(currency_code)
    into v_payment_amount, v_payment_currency
    from payments.payment_entry
   where id = new.parent_id and tenant_id = new.tenant_id and deleted_at is null;
  if v_payment_amount is null then
    raise exception 'Payment allocation names an unknown payment'
      using errcode = '23503';
  end if;
  select coalesce(sum(allocated_amount), 0) into v_allocated
    from payments.payment_allocation
   where tenant_id = new.tenant_id and parent_id = new.parent_id
     and parent_field = new.parent_field and deleted_at is null
     and id <> new.id;
  if v_allocated + new.allocated_amount > v_payment_amount then
    raise exception 'Payment allocation exceeds the payment amount'
      using errcode = '23514';
  end if;

  v_table := case new.invoice_type
    when 'Sales Invoice' then 'invoicing.sales_invoice'
    else 'invoicing.purchase_invoice' end;
  execute format(
    'select id, name, docstatus, outstanding_amount, upper(currency_code) as currency_code'
    ' from %s where id = $1 and tenant_id = $2 and deleted_at is null', v_table)
    into v_invoice using new.invoice, new.tenant_id;
  if v_invoice.id is null then
    raise exception 'Payment allocation names an unknown invoice'
      using errcode = '23503';
  end if;
  if v_invoice.docstatus <> 1 then
    raise exception 'Payment allocation names an invoice that is not submitted'
      using errcode = '23514';
  end if;
  if v_invoice.currency_code <> v_payment_currency then
    raise exception 'Payment allocation names an invoice in another currency'
      using errcode = '23514';
  end if;
  if new.allocated_amount > v_invoice.outstanding_amount then
    raise exception 'Payment allocation exceeds the invoice outstanding amount'
      using errcode = '23514';
  end if;
  select coalesce(sum(allocated_amount), 0) into v_allocated
    from payments.payment_allocation
   where tenant_id = new.tenant_id and parent_id = new.parent_id
     and parent_field = new.parent_field and invoice = new.invoice
     and deleted_at is null and id <> new.id;
  if v_allocated + new.allocated_amount > v_invoice.outstanding_amount then
    raise exception 'Payment allocation exceeds the invoice outstanding amount'
      using errcode = '23514';
  end if;
  return new;
end $$;

revoke all on function payments.check_payment_allocation()
  from public, anon, authenticated;
