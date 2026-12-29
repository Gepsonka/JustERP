/* eslint-disable @typescript-eslint/no-deprecated --
 * False positive: Docusaurus sidebar items are a union with `string`, so the
 * category `link` key resolves against the deprecated `String.prototype.link`.
 */
import type { SidebarsConfig } from "@docusaurus/plugin-content-docs";

const sidebars: SidebarsConfig = {
  internal: [
    "index",
    {
      type: "category",
      label: "Contributing",
      link: { type: "doc", id: "contributing/index" },
      items: [
        "contributing/index",
        "contributing/testing",
        "contributing/ci-scopes",
        "contributing/conventions",
        "contributing/frontend-links",
        "contributing/adding-a-chart",
        "contributing/error-boundaries",
        "contributing/upgrade-tests",
        "contributing/adding-a-config-kind",
        "contributing/adding-a-cli-command",
        "contributing/pilot",
      ],
    },
    {
      type: "category",
      label: "Runbooks",
      link: { type: "doc", id: "runbooks/migrations" },
      items: [
        "runbooks/migrations",
        "runbooks/modules",
        "runbooks/tenants",
        "runbooks/incidents",
        "runbooks/audit",
        "runbooks/naming",
        "runbooks/ledgers",
      ],
    },
    {
      type: "category",
      label: "API",
      link: { type: "doc", id: "api/generic-api" },
      items: [
        "api/generic-api",
        "api/openapi-contract",
        "api/printing",
        "api/module-routes",
        "api/modules",
        "api/settings",
        "api/comments",
        "api/attachments",
        "api/users",
        "api/webhooks",
        "api/notifications",
        "api/customization",
        "api/access",
        "custom-fields",
        "custom-entities",
        "theme",
        "workflows",
      ],
    },
    {
      type: "category",
      label: "Modules",
      link: { type: "doc", id: "modules/crm" },
      items: ["modules/crm", "modules/inventory"],
    },
    {
      type: "category",
      label: "Performance",
      link: { type: "doc", id: "performance/benchmarks" },
      items: ["performance/benchmarks"],
    },
    {
      type: "category",
      label: "Architecture",
      link: { type: "doc", id: "architecture" },
      items: [
        "architecture",
        "auth-sidecar",
        "feature-dependencies",
        "i18n-architecture",
        "metadata-compiler",
        "tenant-isolation",
        "adr/README",
        "adr/template",
        "adr/distribution-manifest",
        "adr/build-time-frontend-loading",
        "adr/pgmq-queue-backend",
        "adr/plain-postgres-queue",
        "adr/separate-child-tables",
        "adr/uuidv7-primary-keys",
        "adr/generated-module-schemas",
      ],
    },
  ],
};

export default sidebars;
