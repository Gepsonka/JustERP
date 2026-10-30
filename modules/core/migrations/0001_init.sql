-- Core module tables (forward-only).
select core.create_entity_table('core', 'company', false);

alter table core.company
  add column company_name text,
  add column country text;
