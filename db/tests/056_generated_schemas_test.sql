-- pgTAP: rules every generated module schema keeps (issue #365, ADR 0013).
--
-- Read from the catalogue, so a new table or column is covered without a new
-- test. The schemas are those of the installed modules, metadata synced.
begin;
select plan(8);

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
       and i.indoption::text = j.indoption::text
       and i.indexprs is null and j.indexprs is null
       and i.indpred is null and j.indpred is null$$,
  'no two indexes of a table have the same keys');

-- An index whose keys start another one's is written for nothing. The tenant
-- index that ADR 0006 gives every entity table is the one exception.
select is_empty(
  $$select t.nspname, t.relname, i.indexrelid::regclass, j.indexrelid::regclass
      from (select oid, nspname, relname from module_table
            union all
            select c.oid, n.nspname, c.relname
              from pg_class c join pg_namespace n on n.oid = c.relnamespace
             where c.relkind in ('r', 'p')
               and n.nspname in ('core', 'meta', 'events', 'queue', 'audit')) t
      join pg_index i on i.indrelid = t.oid
      join pg_index j on j.indrelid = t.oid and j.indexrelid <> i.indexrelid
     where starts_with(j.indkey::text || ' ', i.indkey::text || ' ')
       and starts_with(j.indoption::text || ' ', i.indoption::text || ' ')
       and not i.indisunique
       and i.indexrelid::regclass::text !~ ('ix_' || t.relname || '_tenant_id$')
       and i.indexprs is null and i.indpred is null and j.indpred is null$$,
  'no index only repeats the start of another');

-- The parent link of a tree has the index of its foreign key, so the sync adds
-- no (tenant_id, parent) one.
create temporary view tree_index as
  select e.key, count(i.indexrelid)::int as own,
         count(i.indexrelid) filter (where k.keys = array['tenant_id', e.parent])::int as extra
    from (select key, table_name, definition #>> '{tree,parent}' as parent
            from meta.entity where is_active and definition ? 'tree') e
    join module_table t on t.nspname || '.' || t.relname = e.table_name
    left join pg_index i on i.indrelid = t.oid and i.indpred is null
    left join lateral (
      select array_agg(a.attname::text order by o.n) as keys
        from unnest(i.indkey::int2[]) with ordinality o(attnum, n)
        join pg_attribute a on a.attrelid = i.indrelid and a.attnum = o.attnum) k on true
   where i.indexrelid is null
      or k.keys in (array['tenant_id', e.parent], array['tenant_id', e.parent, 'id'])
   group by e.key;
select isnt_empty($$select 1 from tree_index$$, 'there are module trees to check');
select is_empty(
  $$select key, own, extra from tree_index where own <> 1 or extra <> 0$$,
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
