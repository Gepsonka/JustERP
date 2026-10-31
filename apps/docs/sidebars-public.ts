import type { SidebarsConfig } from "@docusaurus/plugin-content-docs";

const sidebars: SidebarsConfig = {
  public: [
    { type: "doc", id: "index" },
    {
      type: "category",
      label: "Deployment",
      link: { type: "doc", id: "deployment/choosing-modules" },
      items: ["deployment/choosing-modules"],
    },
    {
      type: "category",
      label: "Modules",
      link: { type: "doc", id: "modules/optional-modules" },
      items: ["modules/optional-modules"],
    },
    {
      type: "category",
      label: "Module authoring",
      link: { type: "doc", id: "authoring/index" },
      items: ["authoring/index", "authoring/definition"],
    },
    {
      type: "category",
      label: "Extensions",
      link: { type: "doc", id: "extensions/index" },
      items: ["extensions/index"],
    },
    {
      type: "category",
      label: "API",
      link: { type: "doc", id: "api/index" },
      items: ["api/index", "api-reference/index", "api-reference/paths", "api-reference/schemas"],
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
  ],
};

export default sidebars;
