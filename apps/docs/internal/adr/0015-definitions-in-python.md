# ADR-0015: entity and table definitions are written in Python

- Date: 2026-12-27
- Status: accepted
- Deciders: maintainer (epic #567); the model, the loader and the file format, implementation (issue #560)
- Supersedes: the YAML files of [ADR 0013](0013-generated-module-schemas.md) (decisions 1 and 2); the rest of it stands
- Superseded by: none

## Context

Modules described their entities ([§7.3](/root/ARCHITECTURE#73-entity-definition-python))
in YAML and everything else in Python. YAML has no completion and no type
check, its rules were in a JSON schema, in `metadata/sync.py` and in the schema
compiler, and nine places in the code opened the files themselves. Users should also
be able to define entities in the app (issue #564), so the same definition has
to exist as data.

## Decision

1. **One class for each entity, table or patch.** `class Address(Entity)` with
   `customer = Link("crm.Customer", in_filter=True)`: the options of the class
   are plain attributes, every field is an attribute, and their order is the
   order of the fields. The key is `<module>.<class name>`; the module is the
   schema of the `table`. Labels are derived from names and written only where
   they differ. Other modules' entities are named by key, never imported,
   because they may be missing from the build.
2. **The definition is JSON.** A class becomes an `EntityDefinition`,
   `TableDefinition` or `EntityPatchDefinition`, which hold the same JSON as
   `meta.*`. `from_json` and `to_json` lose nothing, and an option that is
   written as `False` differs from one that is not written.
   `erp_core.definitions.source` writes the JSON back as the Python file a
   person would write, formatted, and reads that file again before anybody gets it.
   Definitions made in the app use the same
   three classes. Data from outside is limited (1 MB, 50,000 values, 32 levels, 500
   fields) and may hold nothing that JSON, Postgres or a file cannot; every mistake is
   a `DefinitionError` that names its place.
3. **An option is declared once**, as a key of a typed dict in
   `erp_core.definitions.options`. mypy takes the keyword arguments of `Link(...)`
   from it, the check at run time its rules, and forms and editors their JSON Schema.
   Rules between the parts of an entity (a ledger dimension must be a field) stay in
   `metadata/sync.py` and work on the data, wherever it comes from. Those that need
   nothing but the definition itself (names that are there twice, a title that is no
   field, a default that does not fit) are in `erp_core.definitions.contradictions`.
4. **A definition file only describes.** It may import `erp_core.definitions`
   and its neighbours, and holds classes, plain values, comprehensions over
   values in the file and calls of the definition classes. A condition, a function, a
   builtin, a name that is given twice or another import is refused, by the loader for every module and by
   `tools/ci/check_definitions.py` for this repository. So the same file gives the
   same definition on every machine.
5. **One loader** (`erp_core.definitions.loader`) reads
   `src/<package>/definitions/*.py`, for the sync, the schema compiler, the
   drift check, `erp build`, the translations, the CI guards and the MCP server. It
   runs the files by path, checked, and does not import the module's package.
6. **Both formats work until the epic is done.** A module uses Python or YAML
   for its entities, tables and entity patches, never both. The YAML goes through the same
   model. `tools/definitions/convert_definitions.py <module>` converts a
   module with its comments and deletes the YAML after comparing the two.
   `compare_definitions.py <commit>` beside it compares all modules with a commit:
   definitions, rows of `meta.*`, statements for the tables and translation keys.
   YAML is left in crm, invoicing, notifications and purchasing (issue #561).

## Alternatives considered

- **Keep YAML, generate the types**: two languages for one description stay,
  and so does the schema next to the code.
- **SQLAlchemy or Pydantic models as the definition**: they describe a table or
  a payload, not a document with labels, lists and permissions, and they are
  not data: the app could not make one.
- **Register definitions from the module's entry point** (`Module.register`):
  importing a module package runs its routers and services, which takes about
  two seconds each and needs the module installed. `erp build` checks modules
  that are only downloaded, and `erp db check` needs no running code.
- **Trust the files, check them in CI only**: a module from another repository
  never passes our CI.
- **Shared base classes and mixins for fields**: a reader would have to open
  several files to know an entity. A definition class has one base class; two
  files can share a list of choices.

## Consequences

- An editor completes and mypy checks what an entity can say; a mistake names the
  file, the line and the field.
- The definitions are in the module's wheel. `metadata/` is not (it still holds
  views, permissions, workflows and reports, issue #562).
- A new option goes into `options.py`, and into the order of the arguments in
  `source.py`.
- A field that is called like an option of the class, or like a Python keyword,
  is written with an underscore at the end (`description_`); the data has its real
  name.
- `schemas/entity.schema.json` and `schemas/table.schema.json` are gone: nothing
  but editors read them. The first line of the YAML files that are left points to them
  in vain.

## Open questions

- How definitions made in the app are stored, versioned and applied: issue #564
  (ADR 0016).
- Views, permissions and workflows in Python: issue #562.
