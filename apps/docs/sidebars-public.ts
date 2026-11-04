import type { SidebarsConfig } from "@docusaurus/plugin-content-docs";

const sidebars: SidebarsConfig = {
  public: [
    { type: "doc", id: "index" },
    { type: "doc", id: "getting-started" },
    { type: "doc", id: "working-with-documents" },
    { type: "doc", id: "profile" },
    { type: "doc", id: "translations" },
    {
      type: "category",
      label: "Administration",
      link: { type: "doc", id: "administration/custom-fields" },
      items: [
        "administration/custom-fields",
        "administration/themes",
        "administration/customizing-forms",
        "administration/workflows",
        "administration/permissions",
        "administration/users-and-invitations",
        "administration/languages",
        "administration/modules",
        "administration/naming-and-audit",
        "administration/compliance",
        "administration/webhooks",
        "administration/notifications",
      ],
    },
    {
      type: "category",
      label: "Modules",
      link: { type: "doc", id: "modules/crm" },
      items: [
        "modules/crm",
        "modules/masterdata",
        "modules/inventory",
        "modules/printing",
        "modules/import-export",
        "modules/config-as-code",
        "modules/config-format",
        "modules/compliance",
        "modules/notifications",
        "modules/optional-modules",
      ],
    },
    {
      type: "category",
      label: "Module authoring",
      link: { type: "doc", id: "authoring/index" },
      items: [
        "authoring/index",
        "authoring/definition",
        "authoring/features",
        "authoring/ledgers",
        "authoring/trees",
        "authoring/translations",
      ],
    },
    {
      type: "category",
      label: "Extensions",
      link: { type: "doc", id: "extensions/index" },
      items: ["extensions/index", "extensions/lifecycle-hooks", "extensions/controllers"],
    },
    {
      type: "category",
      label: "API",
      link: { type: "doc", id: "api/index" },
      items: [
        "api/index",
        "api/conventions",
        "api-reference/index",
        "api-reference/paths",
        "api-reference/schemas",
      ],
    },
    {
      type: "category",
      label: "Remote modules",
      link: { type: "doc", id: "remote-modules/index" },
      items: ["remote-modules/index"],
    },
    {
      type: "category",
      label: "Frontend",
      link: { type: "doc", id: "frontend/index" },
      items: ["frontend/index"],
    },
    {
      type: "category",
      label: "Deployment",
      link: { type: "doc", id: "deployment/choosing-modules" },
      items: ["deployment/choosing-modules", "deployment/self-hosting", "deployment/upgrading"],
    },
    { type: "doc", id: "not-available-yet" },
  ],
};

export default sidebars;
