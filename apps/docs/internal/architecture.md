---
title: Architecture index
---

# Architecture index

[`ARCHITECTURE.md`](/root/ARCHITECTURE) is the full design (v0.1). It stays
a single document; this page is its navigable index — one line per numbered
section, linking to the section anchor.

## Product and principles

- [§1. Vision and Design Principles](/root/ARCHITECTURE#1-vision-and-design-principles): metadata first, extend-never-fork, one write path, boring infrastructure.
- [§2. Technology Stack](/root/ARCHITECTURE#2-technology-stack): plain Postgres 17 plus RustFS and the BetterAuth sidecar, FastAPI, React/shadcn, and the test tooling per layer.
- [§3. High-Level Architecture](/root/ARCHITECTURE#3-high-level-architecture): engine, worker, Realtime, and remote modules with the responsibility split.
- [§4. Core Concepts (Glossary)](/root/ARCHITECTURE#4-core-concepts-glossary): entities, documents, modules, controllers, hooks, patches, docstatus.

## Data and tenancy

- [§5. Tenancy Model](/root/ARCHITECTURE#5-tenancy-model): shared database and schema with `tenant_id` on every row (chosen over per-tenant schemas or projects).
- [§6. Data Layer](/root/ARCHITECTURE#6-data-layer): schemas, standard columns, the `create_entity_table` helper, tenant isolation in the engine (tenant SQL guards, composite keys; contributor guide: [Tenant isolation](./tenant-isolation.md)), custom-field JSONB, pooler notes.

## Metadata and customization

- [§7. Metadata System](/root/ARCHITECTURE#7-metadata-system): YAML authoring, `meta.*` tables, field types, stable view element IDs, compilation and cache invalidation.
- [§8. Customization Layers](/root/ARCHITECTURE#8-customization-layers): base → module patches → tenant customizations → user preferences, with tightening-only safety rules.

## Modules and extension

- [§9. Module System](/root/ARCHITECTURE#9-module-system): manifest, entry-point discovery, lifecycle, versioning, Apps catalog, distribution manifest and `erp build`, independent repositories, `erp dev`/`erp test`.
- [§10. Extension Mechanisms](/root/ARCHITECTURE#10-extension-mechanisms): entity/view patches, hooks, controller mixins, async handlers, routers, services, frontend extensions (server scripts come later).

## Runtime

- [§11. Request Lifecycle](/root/ARCHITECTURE#11-request-lifecycle): JWT verification through permission checks to the generic API write path.
- [§12. Generic API](/root/ARCHITECTURE#12-generic-api): metadata-driven CRUD, naming, optimistic locking, submit/cancel, and the filter DSL.
- [§13. Events, Jobs, and Integrations](/root/ARCHITECTURE#13-events-jobs-and-integrations): transactional outbox, background jobs, webhooks, and the MCP server.
- [§14. Remote Modules](/root/ARCHITECTURE#14-remote-modules-out-of-process-fastapi-services): out-of-process FastAPI services, registration, communication, and the Python SDK.
- [§15. Authentication and Permissions](/root/ARCHITECTURE#15-authentication-and-permissions): the BetterAuth sidecar and its JWTs (see [Auth sidecar](auth-sidecar.md)) and the four permission layers with record rules.
- [§16. Workflow Engine](/root/ARCHITECTURE#16-workflow-engine): states, transitions, and approvals on submittable entities.
- [§17. Frontend Architecture](/root/ARCHITECTURE#17-frontend-architecture): metadata-driven rendering, registries, live updates, module API, build-time loading, Customize Form, theming.
- [§18. Reporting](/root/ARCHITECTURE#18-reporting): report builder and print formats over the query builder.
- [§19. Audit, Versioning, and Compliance](/root/ARCHITECTURE#19-audit-versioning-and-compliance): change log, document versions, and retention.
- [§20. Core Business Services](/root/ARCHITECTURE#20-core-business-services): naming series, attachments, currencies, and other shared services.

## Process

- [§21. Repository Layout and Developer Workflow](/root/ARCHITECTURE#21-repository-layout-and-developer-workflow): monorepo layout, daily commands, and Kubernetes deployment.
- [§22. Testing Strategy](/root/ARCHITECTURE#22-testing-strategy): pgTAP, pytest unit/module/contract/isolation suites, Vitest, Playwright, upgrade tests.
- [§23. Security Considerations](/root/ARCHITECTURE#23-security-considerations): single data path, proven tenant scoping, module trust, secrets, signed webhooks.
- [§24. Performance and Scaling](/root/ARCHITECTURE#24-performance-and-scaling): compiled-metadata caching, keyset pagination, partial indexes, worker pools, p95 targets.
- [§25. Worked Example: Building a Module End to End](/root/ARCHITECTURE#25-worked-example-building-a-module-end-to-end): a `quality` module built in nine steps without touching `inventory`.
- [§26. Roadmap](/root/ARCHITECTURE#26-roadmap): Phase 0 through Phase 4 with exit criteria.
- [§27. Decisions](/root/ARCHITECTURE#27-decisions): settled and still-open decisions; settled items have ADRs in [`adr/README.md`](adr/README.md).
