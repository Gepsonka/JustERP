-- Tree entities: hierarchical data with a parent link (ARCHITECTURE.md §7, issue #263).
-- Forward-only.
--
-- * `core.enforce_tree_integrity()` is a BEFORE INSERT OR UPDATE trigger on
--   every tree entity table. In the same transaction it rejects a parent
--   from another tenant (or a deleted/missing parent), a parent equal to
--   the row itself, a cycle (a parent that is a descendant of the row),
--   and a depth beyond the entity's `max_depth` — counting the moved
--   row's own depth plus the height of the subtree below it, so a
--   re-parenting can never push a descendant over the limit. These hold
--   at the DATABASE level whatever code writes the row.
-- * Two transactions re-parenting different nodes could together create a
--   cycle neither sees, so the trigger takes a transaction-scoped
--   advisory lock keyed on tenant and table before checking: tree writes
--   to one table of one tenant are serialised, reads never block.
-- * `core.apply_tree_standards` wires a table as a tree: the
--   `(tenant_id, parent)` access-path index the recursive CTE needs plus
--   the trigger. `core.drop_tree_standards` removes both when an entity
--   stops declaring `tree`. The metadata sync calls them for entities
--   that declare `tree: {parent, max_depth}`; module migrations never do.
set lock_timeout = '5s';

-- Integrity guard for tree entity tables. Runs as the caller (the
-- engine): it reads the table itself, so no SECURITY DEFINER is needed.
-- TG_ARGV[0] is the parent column, TG_ARGV[1] the max depth.
create or replace function core.enforce_tree_integrity()
returns trigger language plpgsql as $$
declare
  v_parent_col text := tg_argv[0];
  v_max_depth int := tg_argv[1]::int;
  v_parent uuid;
  v_parent_tenant uuid;
  v_cycle_hits int;
  v_ancestor_depth int;
  v_subtree_height int;
  v_new_depth int;
begin
  execute format('select ($1).%I', v_parent_col) using new into v_parent;
  if tg_op = 'UPDATE' then
    declare
      v_old_parent uuid;
    begin
      execute format('select ($1).%I', v_parent_col) using old into v_old_parent;
      if v_old_parent is not distinct from v_parent then
        return new;
      end if;
    end;
  end if;
  if v_parent is null then
    return new;
  end if;
  if v_parent = new.id then
    raise exception 'Cannot set %.% parent to itself',
      tg_table_schema, tg_table_name
      using errcode = 'P0001', hint = 'A tree node cannot be its own parent';
  end if;
  -- Serialise tree writes per tenant and table: two concurrent
  -- re-parentings could otherwise create a cycle neither sees.
  perform pg_advisory_xact_lock(
    hashtext(new.tenant_id::text),
    hashtext(tg_table_schema || '.' || tg_table_name));
  -- The parent must be a live row of the same tenant. A missing row, a
  -- deleted row and a foreign-tenant row all fail here with the same
  -- message, so existence in another tenant never leaks.
  execute format(
    'select tenant_id from %I.%I where id = $1 and deleted_at is null',
    tg_table_schema, tg_table_name)
    using v_parent into v_parent_tenant;
  if not found or v_parent_tenant is distinct from new.tenant_id then
    raise exception 'Cannot set %.% parent: the parent does not exist in this tenant',
      tg_table_schema, tg_table_name
      using errcode = 'P0001', hint = 'Parent documents must belong to the same tenant';
  end if;
  -- Walk the parent chain upward: the row itself must not appear (cycle)
  -- and the moved row's depth must stay within the limit. The visited
  -- path guard keeps a corrupted tree (written past the trigger) from
  -- looping forever.
  execute format(
    'with recursive ancestors(id, parent, depth, path) as ('
    ' select id, %I, 1, array[id] from %I.%I'
    '  where id = $1 and tenant_id = $2 and deleted_at is null'
    ' union all'
    ' select c.id, c.%I, a.depth + 1, a.path || c.id'
    '  from %I.%I c join ancestors a on c.id = a.parent'
    ' where c.tenant_id = $2 and c.deleted_at is null'
    '   and a.depth < $3 and not (c.id = any (a.path))'
    ') select count(*) filter (where id = $4), max(depth) from ancestors',
    v_parent_col, tg_table_schema, tg_table_name,
    v_parent_col, tg_table_schema, tg_table_name)
    using v_parent, new.tenant_id, v_max_depth, new.id
    into v_cycle_hits, v_ancestor_depth;
  if v_cycle_hits > 0 then
    raise exception 'Cannot set %.% parent: it would create a cycle',
      tg_table_schema, tg_table_name
      using errcode = 'P0001', hint = 'A node cannot move below one of its own descendants';
  end if;
  v_new_depth := coalesce(v_ancestor_depth, 0) + 1;
  -- The subtree below the moved row keeps its shape, so its height adds
  -- to the moved row's depth. On INSERT the row has no children yet.
  execute format(
    'with recursive offspring(id, parent, depth, path) as ('
    ' select id, %I, 1, array[id] from %I.%I'
    '  where id = $1 and tenant_id = $2 and deleted_at is null'
    ' union all'
    ' select c.id, c.%I, o.depth + 1, o.path || c.id'
    '  from %I.%I c join offspring o on c.%I = o.id'
    ' where c.tenant_id = $2 and c.deleted_at is null'
    '   and o.depth < $3 and not (c.id = any (o.path))'
    ') select max(depth) from offspring',
    v_parent_col, tg_table_schema, tg_table_name,
    v_parent_col, tg_table_schema, tg_table_name, v_parent_col)
    using new.id, new.tenant_id, v_max_depth
    into v_subtree_height;
  if v_new_depth + coalesce(v_subtree_height, 1) - 1 > v_max_depth then
    raise exception 'Cannot set %.% parent: the tree is at most % levels deep',
      tg_table_schema, tg_table_name, v_max_depth
      using errcode = 'P0001', hint = 'Move the node closer to the root';
  end if;
  return new;
end $$;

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
  execute format('drop trigger if exists tree_integrity on %I.%I', p_schema, p_table);
  execute format(
    'create trigger tree_integrity before insert or update on %I.%I'
    ' for each row execute function core.enforce_tree_integrity(%L, %L)',
    p_schema, p_table, p_parent_column, p_max_depth::text);
end $$;

-- Unwire a table that no longer declares `tree` (metadata sync only).
create or replace function core.drop_tree_standards(p_schema text, p_table text)
returns void language plpgsql as $$
begin
  execute format('drop trigger if exists tree_integrity on %I.%I', p_schema, p_table);
  execute format('drop index if exists %I.%I',
    p_schema, 'ix_' || p_table || '_parent');
end $$;

-- The helpers stay out of client hands.
revoke all on function core.enforce_tree_integrity() from public, anon, authenticated;
revoke all on function core.apply_tree_standards(text, text, text, int)
  from public, anon, authenticated;
revoke all on function core.drop_tree_standards(text, text) from public, anon, authenticated;
