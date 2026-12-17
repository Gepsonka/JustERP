---
title: "Tree entities"
sidebar_position: 5
---

# Tree entities

Hierarchical data — charts of accounts, warehouse and item group trees,
territories, departments — is a **tree entity**: one row per node, with a
self-link column holding the parent. The engine understands the parent
link, guards it at the database level, and compiles subtree filters to
one recursive CTE. The kernel ships the mechanism only — no business
hierarchy.

## Declare the tree

An entity with a `tree` block is a hierarchy. The block names the
**parent** link field and caps the root-to-leaf chain with
**`max_depth`** (the root counts as 1, default 32):

```yaml
# modules/inventory/metadata/entities/warehouse.yaml
entity: Warehouse
module: inventory
table: inventory.warehouse
label: Warehouse
tree:
  parent: parent_warehouse
  max_depth: 10
fields:
  - name: warehouse_name
    type: data
  - name: parent_warehouse
    type: link
    target: inventory.Warehouse
```

Rules the sync validates (and the compiler re-checks against the final
field list, so a patch that drops or retargets the parent fails the
compile):

- `parent` names a stored `link` **column** field whose target is the
  entity itself. `custom` (JSONB) parents are refused: the guard and the
  CTE both need a real column.
- `max_depth` is an integer 1..1000.
- A tree is never a child table or a `singleton`: hierarchies need one
  row per node.

## Database guarantees

The sync wires every tree table with
`core.apply_tree_standards(schema, table, parent_column, max_depth)` —
no module SQL needed — which adds the `(tenant_id, parent)` index the
recursive walks use. The kernel's tree rule (a write hook,
`erp_core.kernel.document_guards`) rejects, in the same transaction, a
parent from another tenant (missing and deleted parents fail the same
way, so existence never leaks), a parent equal to the row itself, a cycle
(a parent that is a descendant of the row), and a depth beyond the limit
— counting the moved row's own depth plus the subtree below it, so a
re-parenting can never push a descendant over the limit. One recursive
query checks a whole batch, and tree writes of one tenant serialise on
its tenant row, so two concurrent re-parentings cannot together create a
cycle.

These hold for every write through the engine's data layer, whatever
code makes it. Removing the `tree` block drops the index and the rule on
the next sync.

## Query the tree

The filter DSL walks trees on every list-like endpoint — list, search,
aggregate, export — and in saved filters:

```text
GET /api/v1/resource/inventory.Warehouse?filters={"field":"parent_warehouse","op":"descendant_of","value":"WH-00001"}
```

- `descendant_of` matches rows **below** the anchor, `ancestor_of`
  rows **above** it.
- The value is a document **id or name** (names resolve tenant-scoped
  on the list, search, aggregate and export paths; record rules anchor
  tree operators with document ids). Unknown ids and names give an
  **empty result**, never an error that leaks existence in another
  tenant; an ambiguous name is a `422`.
- `include_self: true` keeps the anchor row itself.
- Every CTE level is tenant-scoped, bounded by `max_depth`, and carries
  a visited-path guard, so corrupted data cannot loop forever. Record
  rules and permission wrappers apply exactly as for any other filter.

Two read endpoints serve trees directly (permission-checked like reads):

```text
GET /api/v1/resource/{entity}/{id}/children   # direct children, list semantics
GET /api/v1/resource/{entity}/{id}/ancestors  # path to the root, root-first
```

The list view's filter builder offers a **Descendant of** input for tree
entities; a dedicated tree view renderer is a follow-up.
