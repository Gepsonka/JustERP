-- pgTAP: rules every generated module schema keeps (issue #365, ADR 0013).
--
-- Read from the catalogue, so a new table or column is covered without a new
-- test. The schemas are those of the installed modules, metadata synced.
begin;
select plan(6);

create temporary view module_table as
  select c.oid, n.nspname, c.relname
    from pg_class c
    join pg_namespace n on n.oid = c.relnamespace
    join meta.installed_module m on m.name = n.nspname
   where c.relkind = 'r';

select ok((select count(*) from module_table) > 50, 'the module tables are there to be read');

-- numeric holds NaN and the infinities, and `x > 0` lets two of them in.
select is_empty(
  $$select t.nspname, t.relname, a.attname
      from module_table t
      join pg_attribute a on a.attrelid = t.oid and a.attnum > 0 and not a.attisdropped
     where a.atttypid = 'numeric'::regtype
       and not exists (
         select 1 from pg_constraint k
          where k.conrelid = t.oid and k.contype = 'c' and k.conkey = array[a.attnum]
            and pg_get_constraintdef(k.oid) = format(
              'CHECK (((%1$I > ''-Infinity''::numeric) AND (%1$I < ''Infinity''::numeric)))',
              a.attname))$$,
  'every number of every module is finite');

-- One index serves a foreign key, its filter and paging: the metadata sync
-- must not add its own next to it.
select is_empty(
  $$select t.nspname, t.relname, i.indexrelid::regclass, j.indexrelid::regclass
      from module_table t
      join pg_index i on i.indrelid = t.oid
      join pg_index j on j.indrelid = t.oid and j.indexrelid > i.indexrelid
     where i.indkey::text = j.indkey::text
       and i.indnatts > 1 -- a singleton also has the standard tenant index
       and i.indoption::text = j.indoption::text
       and i.indexprs is null and j.indexprs is null
       and i.indpred is null and j.indpred is null$$,
  'no two indexes of a table have the same keys');

select is_empty(
  $$select 'accounting.account' where to_regclass('accounting.ix_account_parent') is not null
    union all
    select 'inventory.warehouse' where to_regclass('inventory.ix_warehouse_parent') is not null$$,
  'a tree reuses the index of its parent link');

select is_empty(
  $$select k.conname
      from module_table t
      join pg_constraint k on k.conrelid = t.oid and k.contype = 'f'
     where pg_get_constraintdef(k.oid) not like 'FOREIGN KEY (tenant_id, %'$$,
  'every module foreign key includes the tenant');

select is_empty(
  $$select p.proname from pg_proc p
      join pg_namespace n on n.oid = p.pronamespace
      join meta.installed_module m on m.name = n.nspname$$,
  'no module has a database function');

select * from finish();
rollback;
