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
      label: "Extensions",
      link: { type: "doc", id: "extensions/lifecycle-hooks" },
      items: ["extensions/lifecycle-hooks", "extensions/controllers"],
    },
    {
      type: "category",
      label: "Modules",
      link: { type: "doc", id: "modules/optional-modules" },
      items: ["modules/optional-modules"],
    },
  ],
};

export default sidebars;
