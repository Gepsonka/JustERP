-- pgTAP: labels module tables (issue #90, ARCHITECTURE.md §9.11, §22).
--
-- The keys and checks behind label sizes, templates and the print log.
-- Real tables; the file ends with a rollback.
begin;
select plan(11);

select has_table('labels', 'label_stock', 'stock table exists');
select has_table('labels', 'label_template', 'template table exists');
select has_table('labels', 'print_job', 'print log table exists');

insert into core.tenant (id, name, slug)
values
('90909090-9090-9090-9090-909090909090', 'Labels', 'labels-90-pgtap'),
('90909090-9090-9090-9090-909090909091', 'Labels too', 'labels-90-pgtap-too');

prepare size_of (uuid, text, numeric) as
insert into labels.label_stock (tenant_id, name, title, width_mm, height_mm)
values ($1, core.uuid_v7()::text, $2, $3, 30);
select lives_ok(
  $$execute size_of('90909090-9090-9090-9090-909090909090', 'Shelf', 50)$$, 'a size is stored');
select throws_ok(
  $$execute size_of('90909090-9090-9090-9090-909090909090', 'Shelf', 50)$$,
  '23505', null, 'its title is unique');
select lives_ok(
  $$execute size_of('90909090-9090-9090-9090-909090909091', 'Shelf', 50)$$, 'per tenant');
select throws_ok(
  $$execute size_of('90909090-9090-9090-9090-909090909090', 'Flat', 0)$$,
  '23514', null, 'a label has a width');
select results_eq(
  $$select kind, columns, gap_mm, orientation from labels.label_stock
    where tenant_id = '90909090-9090-9090-9090-909090909090'$$,
  $$values ('roll'::text, 1::bigint, 3::numeric, 'portrait'::text)$$,
  'a new size is a roll with one label across');

prepare job (text, bigint) as
insert into labels.print_job
(tenant_id, name, requested_by, entity_key, document_ids, template_key, template_title,
  stock_title, format, dpi, label_count)
values ('90909090-9090-9090-9090-909090909090', core.uuid_v7()::text, core.uuid_v7(),
  'inventory.Item', array[core.uuid_v7()], 'inventory.item', 'Item label', 'Shelf', $1, $2, 1);
select lives_ok($$execute job('zpl', 203)$$, 'a ZPL job is stored');
select throws_ok($$execute job('epl', null)$$, '23514', null, 'other printer languages are not');
select throws_ok($$execute job('zpl', 600)$$, '23514', null, 'nor other resolutions');

select * from finish();
rollback;
