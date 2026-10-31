---
name: docs-docusaurus
description: Documentation specialist. Use for any documentation work: all JustERP docs are written in Docusaurus (apps/docs: internal for contributors, public for users, admins and module developers); never another generator, wiki or document tool. Covers where docs live, what to write, the generated API reference and the docs build.
---

# Documentation (Docusaurus)

**Directive: all JustERP documentation is written in Docusaurus.** There is one documentation system; no other generator, wiki or document tool is used.

## Where docs live

- One site: `apps/docs` (pnpm workspace package `@justerp/docs`, Docusaurus 3, TypeScript config), with two docs instances:
  - `internal`, in `apps/docs/internal/`: for people building JustERP itself (contributor guide, ADRs, runbooks, architecture index).
  - `public`, in `apps/docs/public/`: for end users, tenant admins, module developers and self-hosters (user and admin guides, module authoring, API reference, deployment).
- Pages are Markdown or MDX with front matter; sidebars are TypeScript files next to the config. Diagrams use Mermaid (`@docusaurus/theme-mermaid`), never images of diagrams without a source.
- Files that stay at the repository root because code, tickets and tooling refer to them by name: `README.md` (short; links into the site), `ARCHITECTURE.md` (the source of truth, cited as "§9.8" in code and issues) and `skills/*.md` (coding conventions). The site renders them from where they are; there is no second committed copy. Everything else lives under `apps/docs`.
- Not allowed: MkDocs, Sphinx, GitBook, wikis, Notion or Confluence exports, standalone HTML docs, or documentation that exists only in an issue, a pull request or a chat.

## Rules

1. A change that alters a command, an API, a configuration option, a module contract, behaviour users see, or an operational procedure updates the docs in the same pull request.
2. Reference material that comes from code (OpenAPI, entity and metadata reference, CLI help) is generated into the site at build time, never copied by hand.
3. The docs build is a CI gate: `pnpm --filter @justerp/docs build` runs whenever the docs or the files the site renders change (the `docs` CI scope), with broken links, broken anchors and broken Markdown links set to `throw`. Preview locally with `pnpm --filter @justerp/docs start`.
4. Write for the reader's task: one page, one purpose; commands are copy-pasteable and verified; features that do not exist yet are marked as planned; no marketing language.
5. Public docs are versioned per release with Docusaurus versioning once the first release is cut.
6. Docusaurus and every plugin must satisfy `license-policy.toml` (Docusaurus itself is MIT).
