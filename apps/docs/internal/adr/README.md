# Architecture Decision Records

Decisions that are settled live here as ADRs. Start with
[`0000-template.md`](0000-template.md) when recording a new one: context,
decision, alternatives, consequences, open questions.

## Accepted

| ADR                                             | Decision                                                                                         |
| ----------------------------------------------- | ------------------------------------------------------------------------------------------------ |
| [0001](0001-distribution-manifest.md)           | `dist-manifest.json` + `erp build` for reproducible installs                                     |
| [0002](0002-build-time-frontend-loading.md)     | Module UI ships in the web-app build, not via federation (runtime loading added by 0007)         |
| [0007](0007-runtime-frontend-module-loading.md) | Runtime ES-module bundles via import maps; build-time stays the default                          |
| [0003](0003-pgmq-queue-backend.md)              | pgmq behind the transactional outbox (superseded by 0008)                                        |
| [0008](0008-plain-postgres-queue.md)            | Plain-Postgres `queue.*` transport behind the transactional outbox                               |
| [0004](0004-separate-child-tables.md)           | One-to-many lines in their own tables, not JSONB arrays                                          |
| [0005](0005-uuidv7-primary-keys.md)             | Time-ordered UUIDv7 primary keys                                                                 |
| [0006](0006-index-management.md)                | Index management for sorts, keyset and custom-field filters                                      |
| [0009](0009-wasm-script-sandbox.md)             | WebAssembly runtime for tenant server scripts (no JS isolate service)                            |
| [0010](0010-open-core-licensing.md)             | Every module, kernel and first-party, is open source; no proprietary tier                        |
| [0011](0011-report-engine.md)                   | Reports on Postgres and read replicas; OLAP store only past named load thresholds                |
| [0012](0012-identity-database.md)               | Identity data in its own database; only the sign-in service (`erp_auth`) connects to it          |
| [0013](0013-generated-module-schemas.md)        | Module schemas generated from entity metadata; Alembic writes SQL files, our runner applies them |
| [0014](0014-service-account-scopes.md)          | Service accounts are authorised by scopes, bounded by the people who answer for them             |
| [0015](0015-definitions-in-python.md)           | Entities and tables are Python classes that only describe, with a lossless JSON form             |
| [0016](0016-entities-made-in-the-app.md)        | Records of entities made in the app share one table, partitioned by company, with typed copies   |

## Still open (see `ARCHITECTURE.md` §27)

These §27 items have no ADR because no decision is settled yet. Do not
document them as decided anywhere in `docs/internal/`:

- Runtime module artifact format and store (wheel plus OCI, signed)
- When dedicated database tiers become necessary, and the trigger
- Marketplace and module review process (needed only at public launch)
