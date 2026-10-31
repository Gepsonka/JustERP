import type { SidebarsConfig } from "@docusaurus/plugin-content-docs";

const sidebars: SidebarsConfig = {
  public: [
    { type: "doc", id: "index" },
    { type: "doc", id: "getting-started" },
    { type: "doc", id: "working-with-documents" },
    {
      type: "category",
      label: "Administration",
      link: { type: "doc", id: "administration/custom-fields" },
      items: [
        "administration/custom-fields",
        "administration/permissions",
        "administration/modules",
        "administration/naming-and-audit",
      ],
    },
    {
      type: "category",
      label: "Modules",
      link: { type: "doc", id: "modules/crm" },
      items: ["modules/crm", "modules/optional-modules"],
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
