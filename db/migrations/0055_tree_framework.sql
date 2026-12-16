-- Tree entities: hierarchical data with a parent link (ARCHITECTURE.md §7, issue #263).
-- Forward-only.
--
-- * Tree integrity (a live parent of the same tenant, no cycles, a depth
--   cap counting the moved row's subtree) is a kernel write hook in
--   Python (`erp_core.kernel.document_guards`, issue #358).
-- * `core.apply_tree_standards` adds the `(tenant_id, parent)` access-path
--   index the hook's recursive walk needs. `core.drop_tree_standards`
--   removes it when an entity stops declaring `tree`. The metadata sync
--   calls them for entities
--   that declare `tree: {parent, max_depth}`; module migrations never do.
set lock_timeout = '5s';

-- Wire an existing entity table as a tree (issue #263).
create or replace function core.apply_tree_standards(
  p_schema text, p_table text, p_parent_column text, p_max_depth int default 32
)
returns void language plpgsql as $$
declare
  v_parent_type text;
begin
  if p_schema !~ '^[a-z_][a-z0-9_]*$' or p_table !~ '^[a-z_][a-z0-9_]*$'
     or p_parent_column !~ '^[a-z_][a-z0-9_]*$' then
    raise exception 'Invalid tree identifiers %.%.%',
      p_schema, p_table, p_parent_column
      using errcode = 'P0001';
  end if;
  if p_max_depth is null or p_max_depth < 1 or p_max_depth > 1000 then
    raise exception 'Invalid tree max depth %: expected 1..1000', p_max_depth
      using errcode = 'P0001';
  end if;
  select data_type into v_parent_type
    from information_schema.columns
   where table_schema = p_schema and table_name = p_table and column_name = p_parent_column;
  if not found or v_parent_type <> 'uuid' then
    raise exception 'Cannot wire %.% as a tree: % is not a uuid column',
      p_schema, p_table, p_parent_column
      using errcode = 'P0001', hint = 'The tree parent must be a stored link (uuid) column';
  end if;
  -- The CTE plan's access path: every level seeks (tenant_id, parent).
  execute format('create index if not exists %I on %I.%I (tenant_id, %I)',
    'ix_' || p_table || '_parent', p_schema, p_table, p_parent_column);
end $$;

-- Unwire a table that no longer declares `tree` (metadata sync only).
create or replace function core.drop_tree_standards(p_schema text, p_table text)
returns void language plpgsql as $$
begin
  execute format('drop index if exists %I.%I',
    p_schema, 'ix_' || p_table || '_parent');
end $$;

-- The helpers stay out of client hands.
revoke all on function core.apply_tree_standards(text, text, text, int)
  from public;
revoke all on function core.drop_tree_standards(text, text) from public;
